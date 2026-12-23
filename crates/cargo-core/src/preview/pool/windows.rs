//! Store-specific DACL. All other Windows paths keep their original security descriptors.
use super::*;
use std::mem::{size_of, size_of_val};
use std::{
    ffi::c_void,
    os::windows::{
        ffi::OsStrExt,
        fs::OpenOptionsExt,
        io::{AsRawHandle, FromRawHandle},
    },
    ptr,
};

type Handle = *mut c_void;
#[repr(C)]
struct Security {
    size: u32,
    descriptor: Handle,
    inherit: i32,
}

#[link(name = "advapi32")]
extern "system" {
    fn GetTokenInformation(
        token: Handle,
        kind: u32,
        data: Handle,
        size: u32,
        written: *mut u32,
    ) -> i32;
    fn ConvertSidToStringSidW(sid: Handle, text: *mut *mut u16) -> i32;
    fn ConvertStringSecurityDescriptorToSecurityDescriptorW(
        text: *const u16,
        rev: u32,
        descriptor: *mut Handle,
        size: *mut u32,
    ) -> i32;
    fn GetSecurityInfo(
        h: Handle,
        kind: u32,
        parts: u32,
        owner: *mut Handle,
        group: *mut Handle,
        acl: *mut Handle,
        audit: *mut Handle,
        desc: *mut Handle,
    ) -> u32;
    fn GetAce(acl: Handle, index: u32, ace: *mut Handle) -> i32;
    fn EqualSid(a: Handle, b: Handle) -> i32;
}
#[link(name = "kernel32")]
extern "system" {
    fn CreateDirectoryW(p: *const u16, attrs: *const Security) -> i32;
    fn CreateFileW(
        name: *const u16,
        access: u32,
        share: u32,
        security: *const Security,
        disposition: u32,
        flags: u32,
        template: Handle,
    ) -> Handle;
    fn GetFileInformationByHandle(h: Handle, info: *mut u32) -> i32;
    fn LocalFree(p: Handle) -> Handle;
}

struct Local(Handle);
impl Drop for Local {
    fn drop(&mut self) {
        // SAFETY: only receives LocalAlloc-owned security structures.
        unsafe {
            LocalFree(self.0);
        }
    }
}

fn token() -> Option<[usize; 128]> {
    let mut words = [0usize; 128];
    let mut size = 0;
    // SAFETY: -4 is GetCurrentProcessToken. TOKEN_USER and its SID share this
    // aligned buffer. Never return the embedded pointer after moving the array.
    require(
        unsafe {
            GetTokenInformation(
                -4isize as Handle,
                1,
                words.as_mut_ptr().cast(),
                size_of_val(&words) as u32,
                &mut size,
            )
        } != 0,
    )?;
    // Encode the pointer as a relative word offset across the move.
    words[0] = words[0].checked_sub(words.as_ptr() as usize)?;
    require(words[0] < size as usize)?;
    Some(words)
}

fn owner_only(file: &File) -> Option<()> {
    let words = token()?;
    let (mut owner, mut acl, mut desc) = (ptr::null_mut(), ptr::null_mut(), ptr::null_mut());
    // SAFETY: the OS supplies the owner and ACL in a single descriptor. Only
    // inspect a non-null ACL and the standard ACCESS_ALLOWED_ACE layout.
    unsafe {
        let user = words.as_ptr().byte_add(words[0]).cast_mut().cast();
        require(
            GetSecurityInfo(
                file.as_raw_handle(),
                1,
                5,
                &mut owner,
                ptr::null_mut(),
                &mut acl,
                ptr::null_mut(),
                &mut desc,
            ) == 0,
        )?;
        let _guard = Local(desc);
        require(!owner.is_null() && !acl.is_null() && EqualSid(owner, user) != 0)?;
        require(*acl.cast::<u16>().add(2) == 1)?;
        let mut ace = ptr::null_mut();
        require(GetAce(acl, 0, &mut ace) != 0 && !ace.is_null() && *ace.cast::<u8>() == 0)?;
        require(EqualSid(ace.byte_add(8), user) != 0)
    }
}

// The token default owner can be a group even with a private parent ACL.
// Supply owner and protected DACL atomically, before opening a writable handle.
fn descriptor(directory: bool) -> Option<Local> {
    let words = token()?;
    let mut sid = ptr::null_mut();

    // SAFETY: NUL-terminated strings, current user SID and both allocated
    // descriptors live through the synchronous call. No inherited grants.
    unsafe {
        require(
            ConvertSidToStringSidW(
                words.as_ptr().byte_add(words[0]).cast_mut().cast(),
                &mut sid,
            ) != 0,
        )?;
        let _sid = Local(sid.cast());
        let mut len = 0;
        while *sid.add(len) != 0 {
            len += 1;
        }
        let s = String::from_utf16(std::slice::from_raw_parts(sid, len)).ok()?;
        let flags = if directory { "OICI" } else { "" };
        let text: Vec<_> = format!("O:{s}D:P(A;{flags};FA;;;{s})\0")
            .encode_utf16()
            .collect();
        let mut desc = ptr::null_mut();
        require(
            ConvertStringSecurityDescriptorToSecurityDescriptorW(
                text.as_ptr(),
                1,
                &mut desc,
                ptr::null_mut(),
            ) != 0,
        )?;
        Some(Local(desc))
    }
}

fn attributes(desc: &Local) -> Security {
    Security {
        size: size_of::<Security>() as u32,
        descriptor: desc.0,
        inherit: 0,
    }
}

fn wide_name(path: &Path) -> Option<Vec<u16>> {
    let mut name: Vec<_> = path.as_os_str().encode_wide().collect();
    require(path.is_absolute() && !name.contains(&0))?;
    name.push(0);
    Some(name)
}

pub(super) fn directory(path: &Path) -> Option<()> {
    if !path.try_exists().ok()? {
        let name = wide_name(path)?;
        let desc = descriptor(true)?;
        // SAFETY: name and descriptor remain live for this synchronous call.
        require(unsafe { CreateDirectoryW(name.as_ptr(), &attributes(&desc)) } != 0)?;
    }
    storage::directory(path, false).ok()?;
    let dir = File::options()
        .read(true)
        .custom_flags(0x02200000)
        .open(path)
        .ok()?;
    owner_only(&dir)
}

pub(super) fn record(file: &File, sealed: bool) -> Option<String> {
    owner_only(file)?;
    let m = file.metadata().ok()?;
    require(m.is_file() && !storage::redirected(&m) && m.permissions().readonly() == sealed)?;
    let mut data = [0u32; 13];
    // SAFETY: BY_HANDLE_FILE_INFORMATION consists of 13 DWORDs.
    require(unsafe { GetFileInformationByHandle(file.as_raw_handle(), data.as_mut_ptr()) } != 0)?;
    require(data[10] == 1)?;
    Some(format!("{}-{}-{}", data[7], data[11], data[12]))
}

pub(super) fn open(path: &Path, create: bool) -> Option<File> {
    const OPEN_REPARSE_POINT: u32 = 0x00200000;
    const SHARE_READ_DELETE: u32 = 5;
    if create {
        const GENERIC_READ_WRITE: u32 = 0xc0000000;
        const CREATE_NEW: u32 = 1;
        let name = wide_name(path)?;
        let desc = descriptor(false)?;
        // SAFETY: no borrowing beyond CreateFileW. CREATE_NEW cannot adopt
        // an existing file. The returned handle is transferred exactly once.
        let handle = unsafe {
            CreateFileW(
                name.as_ptr(),
                GENERIC_READ_WRITE,
                SHARE_READ_DELETE,
                &attributes(&desc),
                CREATE_NEW,
                OPEN_REPARSE_POINT,
                ptr::null_mut(),
            )
        };
        require(handle != -1isize as Handle && !handle.is_null())?;
        // SAFETY: the valid, newly owned synchronous handle has no other owner.
        return Some(unsafe { File::from_raw_handle(handle) });
    }
    File::options()
        .read(true)
        .custom_flags(OPEN_REPARSE_POINT)
        .share_mode(SHARE_READ_DELETE)
        .open(path)
        .ok()
}
pub(super) fn seal(file: &File) -> Option<()> {
    let mut p = file.metadata().ok()?.permissions();
    p.set_readonly(true);
    file.set_permissions(p).ok()
}
#[allow(clippy::permissions_set_readonly_false)] // Windows deletion of a verified, retired archive only.
pub(super) fn remove(path: &Path) -> Option<()> {
    let mut p = fs::symlink_metadata(path).ok()?.permissions();
    p.set_readonly(false);
    fs::set_permissions(path, p).ok()?;
    fs::remove_file(path).ok()
}
