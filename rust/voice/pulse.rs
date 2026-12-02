//! The simple PulseAudio API blocks in the server. A short-lived child owns that call so leaving a page can cancel it.
use libloading::Library;
use std::{
    ffi::{c_char, c_int, c_void},
    io::{Read, Write},
    ptr,
};

#[repr(C)]
struct Sample {
    format: c_int,
    rate: u32,
    channels: u8,
}
#[repr(C)]
struct Buffer {
    max: u32,
    target: u32,
    prebuffer: u32,
    minimum: u32,
    fragment: u32,
}
type New = unsafe extern "C" fn(
    *const c_char,
    *const c_char,
    c_int,
    *const c_char,
    *const c_char,
    *const Sample,
    *const c_void,
    *const Buffer,
    *mut c_int,
) -> *mut c_void;
type Transfer = unsafe extern "C" fn(*mut c_void, *mut c_void, usize, *mut c_int) -> c_int;
type Drain = unsafe extern "C" fn(*mut c_void, *mut c_int) -> c_int;
fn reason(code: c_int) -> i32 {
    match code {
        1 | 9 => libc::EACCES,
        3 | 19 => libc::EINVAL,
        5 => libc::ENODEV,
        6 | 11 | 13 => libc::ENOTCONN,
        8 => libc::ETIMEDOUT,
        26 => libc::EBUSY,
        _ => libc::EIO,
    }
}
pub fn stream(record: bool) -> std::result::Result<(), i32> {
    let rate = if record { 16000 } else { 24000 };
    let frame = (rate / 50 * 2) as usize;
    let spec = Sample {
        format: 3,
        rate,
        channels: 1,
    };
    let buf = Buffer {
        max: u32::MAX,
        target: if record { u32::MAX } else { 5 * frame as u32 },
        prebuffer: u32::MAX,
        minimum: u32::MAX,
        fragment: if record { frame as u32 } else { u32::MAX },
    };
    let mut e = 0;
    unsafe {
        let lib = Library::new("libpulse-simple.so.0").map_err(|_| libc::ENOSYS)?;
        let open = lib
            .get::<New>(b"pa_simple_new\0")
            .map_err(|_| libc::ENOSYS)?;
        let free = lib
            .get::<unsafe extern "C" fn(*mut c_void)>(b"pa_simple_free\0")
            .map_err(|_| libc::ENOSYS)?;
        let transfer = lib
            .get::<Transfer>(if record {
                b"pa_simple_read\0"
            } else {
                b"pa_simple_write\0"
            })
            .map_err(|_| libc::ENOSYS)?;
        let drain = lib
            .get::<Drain>(b"pa_simple_drain\0")
            .map_err(|_| libc::ENOSYS)?;
        let handle = open(
            ptr::null(),
            c"KimiRC".as_ptr(),
            if record { 2 } else { 1 },
            ptr::null(),
            if record { c"Dictation" } else { c"Read aloud" }.as_ptr(),
            &spec,
            ptr::null(),
            &buf,
            &mut e,
        );
        if handle.is_null() {
            return Err(reason(e));
        }
        let result = (|| {
            let mut out = std::io::stdout().lock();
            out.write_all(b"R")
                .and_then(|_| out.flush())
                .map_err(|_| libc::EPIPE)?;
            if record {
                let mut data = vec![0u8; frame];
                for _ in 0..120 * 50 {
                    if transfer(handle, data.as_mut_ptr().cast(), frame, &mut e) < 0 {
                        return Err(reason(e));
                    }
                    out.write_all(&data)
                        .and_then(|_| out.flush())
                        .map_err(|_| libc::EPIPE)?;
                }
            } else {
                let mut input = std::io::stdin().lock();
                let mut data = [0u8; 4096];
                let mut left = 0;
                loop {
                    let count = input.read(&mut data[left..]).map_err(|_| libc::EIO)?;
                    if count == 0 {
                        if left != 0 {
                            return Err(libc::EINVAL);
                        }
                        break;
                    }
                    let len = count + left;
                    let aligned = len & !1;
                    if aligned > 0
                        && transfer(handle, data.as_mut_ptr().cast(), aligned, &mut e) < 0
                    {
                        return Err(reason(e));
                    }
                    left = len - aligned;
                    if left != 0 {
                        data[0] = data[aligned];
                    }
                }
                if drain(handle, &mut e) < 0 {
                    return Err(reason(e));
                }
            }
            Ok(())
        })();
        free(handle);
        result
    }
}
