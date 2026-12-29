#![no_std]
pub struct SpinLockGuard { lock:u64,owner:u64, live:bool }
unsafe extern "C" {
    fn spin_begin(lock:u64,owner:u64)->bool;
    fn spin_end(lock:u64,owner:u64);
}
pub fn try_lock(lock:u64,owner:u64)->Option<SpinLockGuard> {
    if unsafe { spin_begin(lock,owner) } {
        Some(SpinLockGuard { lock,owner, live:true })
    } else {None}
}
pub fn unlock(g:&mut SpinLockGuard,lock:u64,owner:u64) {
    unsafe { spin_end(lock,owner) }
    g.live=false;
}
impl Drop for SpinLockGuard {fn drop(&mut self) {if self.live { unsafe { spin_end(self.lock,self.owner) } self.live=false; }}}
