//! File URIs are names, never authority. Decode once, check each separator
//! before normalizing, then require an exact on-disk identity for navigation.
use core_verify::storage;
use serde_json::{json, Value};
use std::{
    fmt::Write,
    path::{Path, PathBuf},
};

fn component(raw: &str) -> Option<String> {
    let mut bytes = raw.bytes();
    let mut out = Vec::with_capacity(raw.len());
    while let Some(b) = bytes.next() {
        let decoded = if b == b'%' {
            let hi = char::from(bytes.next()?).to_digit(16)?;
            let lo = char::from(bytes.next()?).to_digit(16)?;
            (hi * 16 + lo) as u8
        } else if b.is_ascii_alphanumeric() || b"-_.~!$&'()*+,;=:@".contains(&b) {
            b
        } else {
            return None;
        };
        out.push(decoded);
    }
    let name = String::from_utf8(out).ok()?;
    if matches!(name.as_str(), "" | "." | "..")
        || name.contains(['/', '\\'])
        || name.chars().any(char::is_control)
    {
        return None;
    }
    Some(name)
}

#[cfg(windows)]
fn special(name: &str) -> bool {
    // Win32 device aliases, streams and implicit truncation.
    let head = name
        .split('.')
        .next()
        .unwrap_or("")
        .trim_end()
        .to_ascii_uppercase();
    name.ends_with([' ', '.'])
        || name.contains([':', '*', '?', '"', '<', '>', '|'])
        || matches!(
            head.as_str(),
            "AUX" | "CON" | "CONIN$" | "CONOUT$" | "NUL" | "PRN"
        )
        || ["COM", "LPT"].into_iter().any(|prefix| {
            head.strip_prefix(prefix).is_some_and(|suffix| {
                suffix.chars().count() == 1 && "0123456789¹²³".contains(suffix)
            })
        })
}

pub(super) fn path(uri: &str) -> Option<PathBuf> {
    // No authority, query, fragment, UNC share, relative path or dot segment.
    let raw = uri.strip_prefix("file:///")?;
    let parts = raw.strip_suffix('/').unwrap_or(raw).split('/');
    #[cfg(windows)]
    let (mut out, parts) = {
        let mut rest = parts;
        let drive = component(rest.next()?)?;
        let [letter, b':'] = drive.as_bytes() else {
            return None;
        };
        if !letter.is_ascii_alphabetic() || !raw.contains('/') {
            return None;
        }
        (
            PathBuf::from(format!("{}:\\", char::from(letter.to_ascii_uppercase()))),
            rest,
        )
    };
    #[cfg(not(windows))]
    let mut out = PathBuf::from("/");
    for part in parts {
        let name = component(part)?;
        #[cfg(windows)]
        if special(&name) {
            return None;
        }
        out.push(name);
    }
    Some(out)
}

pub(super) fn uri(file: &Path) -> Option<String> {
    if !file.is_absolute() {
        return None;
    }
    let raw = file.to_str()?;
    #[cfg(windows)]
    let raw = &format!(
        "/{}",
        raw.strip_prefix(r"\\?\").unwrap_or(raw).replace('\\', "/")
    );
    let mut out = String::from("file://");
    for b in raw.bytes() {
        if b.is_ascii_alphanumeric() || b"-_.~/:".contains(&b) {
            out.push(char::from(b));
        } else {
            write!(out, "%{b:02X}").ok()?;
        }
    }
    path(&out)?;
    Some(out)
}

#[cfg(unix)]
fn single_link(_: &Path, metadata: &std::fs::Metadata) -> bool {
    use std::os::unix::fs::MetadataExt;
    metadata.nlink() == 1
}

#[cfg(windows)]
fn single_link(file: &Path, _: &std::fs::Metadata) -> bool {
    use std::os::windows::{fs::OpenOptionsExt, io::AsRawHandle};
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetFileInformationByHandle(h: *mut std::ffi::c_void, data: *mut u32) -> i32;
    }
    let Ok(handle) = std::fs::File::options()
        .read(true)
        .custom_flags(0x0020_0000)
        .open(file)
    else {
        return false;
    };
    let mut data = [0u32; 13];
    // SAFETY: the live handle and BY_HANDLE_FILE_INFORMATION (13 DWORDs)
    // outlive the call. DWORD 10 is nNumberOfLinks.
    let ok = unsafe { GetFileInformationByHandle(handle.as_raw_handle(), data.as_mut_ptr()) };
    ok != 0 && data[0] & 0x400 == 0 && data[10] == 1
}

pub(super) fn safe(file: &Path) -> bool {
    // Walk from the root before resolving anything below a redirected parent.
    if uri(file).is_none()
        || !file
            .parent()
            .is_some_and(|p| storage::directory(p, false).is_ok())
    {
        return false;
    }
    file.symlink_metadata().is_ok_and(|m| {
        !storage::redirected(&m)
            && (m.is_dir() || (m.is_file() && single_link(file, &m)))
            && core_engine::source_path(file)
    })
}

// Ranges exclude terminators. A CRLF pair has no representable middle
// position. Keep the empty final line, including for an empty document.
fn lines(text: &str) -> impl Iterator<Item = (usize, &str)> {
    let mut next = Some(0);
    std::iter::from_fn(move || {
        let start = next.take()?;
        let rest = &text[start..];
        let Some(end) = rest.find(['\r', '\n']) else {
            return Some((start, rest));
        };
        next = Some(
            start
                + end
                + if rest[end..].starts_with("\r\n") {
                    2
                } else {
                    1
                },
        );
        Some((start, &rest[..end]))
    })
}

fn position(source: &str, byte: usize, utf8: bool) -> Option<Value> {
    let (line, (base, text)) = lines(source)
        .enumerate()
        .find(|(_, (base, text))| byte <= base + text.len())?;
    let before = text.get(..byte.checked_sub(base)?)?;
    let character = if utf8 {
        before.len()
    } else {
        before.encode_utf16().count()
    };
    Some(json!({"line":line,"character":character}))
}

pub(super) fn range(source: &str, start: usize, end: usize, utf8: bool) -> Option<Value> {
    if end < start {
        return None;
    }
    let start = position(source, start, utf8)?;
    let end = position(source, end, utf8)?;
    Some(json!({"start":start,"end":end}))
}

pub(super) fn offset(source: &str, position: &Value, utf8: bool) -> Option<usize> {
    let line = usize::try_from(position["line"].as_u64()?).ok()?;
    let mut units = usize::try_from(position["character"].as_u64()?).ok()?;
    let (base, text) = lines(source).nth(line)?;
    if utf8 {
        return text.is_char_boundary(units).then(|| base + units);
    }
    for (byte, ch) in text.char_indices() {
        if units == 0 {
            return Some(base + byte);
        }
        units = units.checked_sub(ch.len_utf16())?;
    }
    (units == 0).then_some(base + text.len())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn escaped_file_uri_is_local_and_unambiguous() {
        let base = if cfg!(windows) {
            "file:///C:/src"
        } else {
            "file:///src"
        };
        let encoded = format!("{base}/%E4%B8%AD%20%23%3F%25%F0%9F%98%80.rs");
        // '?' is legal on Unix only.
        #[cfg(windows)]
        let encoded = encoded.replace("%3F", "");
        let file = path(&encoded).unwrap();
        assert_eq!(uri(&file), Some(encoded));
        assert!(file.ends_with(if cfg!(windows) {
            "中 #%😀.rs"
        } else {
            "中 #?%😀.rs"
        }));
        for tail in [
            "../escape",
            "%2e%2E/a",
            "a/./b",
            "a//b",
            "a%2fb",
            "a%5Cb",
            "%",
            "%F",
            "%FG",
            "%00",
            "%C0%AF",
            "a#b",
            "a?b",
            "a b",
        ] {
            assert!(path(&format!("{base}/{tail}")).is_none(), "{tail}");
        }
        for uri in [
            "https://example.org/a",
            "file://host/share",
            "file:////remote",
            "file:relative",
        ] {
            assert!(path(uri).is_none());
        }
        assert_eq!(
            path(&format!("{base}/%252e")),
            path(base).map(|p| p.join("%2e"))
        );
    }

    #[cfg(windows)]
    #[test]
    fn drive_spelling_normalizes_but_devices_are_forbidden() {
        assert_eq!(
            path("file:///c%3a/src/lib.rs"),
            Some(PathBuf::from(r"C:\src\lib.rs"))
        );
        assert_eq!(
            uri(Path::new(r"\\?\C:\src\lib.rs")).as_deref(),
            Some("file:///C:/src/lib.rs")
        );
        for bad in [
            "C:relative",
            "C:/CON.rs",
            "C:/a%3Astream",
            "C:/a/LPT1",
            "C:/a.",
            "C:/a%20",
        ] {
            assert!(path(&format!("file:///{bad}")).is_none());
        }
    }

    #[test]
    fn exact_positions_do_not_round_split_scalars_or_terminators() {
        let s = "中😀Z\r\nβ\ra\n";
        let r = range(s, 3, 7, false).unwrap();
        assert_eq!(
            r,
            json!({"start":{"line":0,"character":1},"end":{"line":0,"character":3}})
        );
        assert_eq!(range(s, 3, 7, true).unwrap()["end"]["character"], 7);
        assert_eq!(
            position(s, 10, false),
            Some(json!({"line":1,"character":0}))
        );
        assert_eq!(
            position(s, s.len(), false),
            Some(json!({"line":3,"character":0}))
        );
        assert!(range(s, 7, 3, false).is_none());
        assert!(offset(s, &json!({"line":0,"character":2}), false).is_none());
        assert!(offset(s, &json!({"line":0,"character":4}), true).is_none());
        for utf8 in [false, true] {
            for byte in 0..=s.len() {
                let p = position(s, byte, utf8);
                if s.is_char_boundary(byte) && byte != 9 {
                    assert_eq!(offset(s, &p.unwrap(), utf8), Some(byte));
                } else {
                    assert!(p.is_none());
                }
            }
            assert!(offset(s, &json!({"line":1,"character":3}), utf8).is_none());
            assert!(offset(s, &json!({"line":4,"character":0}), utf8).is_none());
            assert!(offset(s, &json!({"line":-1,"character":0}), utf8).is_none());
        }
    }

    #[test]
    fn refuse_aliased_sources_and_redirected_parents() {
        use std::fs;
        let dir = std::env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("core-lsp-location-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let src = dir.join("source.rs");
        assert!(safe(&dir));
        assert!(!safe(&src));
        fs::write(&src, "").unwrap();
        assert!(safe(&src));
        #[cfg(unix)]
        {
            let alias = dir.join("alias");
            std::os::unix::fs::symlink(&dir, &alias).unwrap();
            assert!(!safe(&alias));
            assert!(!safe(&alias.join("source.rs")));
            fs::remove_file(alias).unwrap();
        }
        fs::hard_link(&src, dir.join("second.rs")).unwrap();
        assert!(!safe(&src));
        fs::remove_dir_all(dir).unwrap();
    }
}
