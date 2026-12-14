//! CPython's bundled Expat through `pyexpat.expat_CAPI`: the tokenizer PA01 already uses.
//! Handlers are pure Rust and the parser uses the C allocator, so parsing runs without the GIL.

use std::os::raw::{c_char, c_int, c_void};
use std::ptr;

use pyo3::ffi;
use pyo3::prelude::*;

pub type Parser = *mut c_void;
pub type StartElement = unsafe extern "C" fn(*mut c_void, *const c_char, *const *const c_char);
pub type EndElement = unsafe extern "C" fn(*mut c_void, *const c_char);
pub type CharData = unsafe extern "C" fn(*mut c_void, *const c_char, c_int);
pub type StartNamespace = unsafe extern "C" fn(*mut c_void, *const c_char, *const c_char);
pub type StartDoctype =
    unsafe extern "C" fn(*mut c_void, *const c_char, *const c_char, *const c_char, c_int);

/// Field order follows CPython 3.13 `Include/pyexpat.h`. Unused entries stay opaque.
#[repr(C)]
pub struct Capi {
    magic: *const c_char,
    size: c_int,
    major: c_int,
    minor: c_int,
    micro: c_int,
    error_string: *const c_void,
    get_error_code: *const c_void,
    get_error_column: *const c_void,
    get_error_line: *const c_void,
    parse: unsafe extern "C" fn(Parser, *const c_char, c_int, c_int) -> c_int,
    parser_create: unsafe extern "C" fn(*const c_char, *const c_void, *const c_char) -> Parser,
    parser_free: unsafe extern "C" fn(Parser),
    set_character_data: unsafe extern "C" fn(Parser, Option<CharData>),
    set_comment: *const c_void,
    set_default_expand: *const c_void,
    set_element: unsafe extern "C" fn(Parser, Option<StartElement>, Option<EndElement>),
    set_namespace: unsafe extern "C" fn(Parser, Option<StartNamespace>, Option<EndElement>),
    set_processing_instruction: *const c_void,
    set_unknown_encoding: *const c_void,
    set_user_data: unsafe extern "C" fn(Parser, *mut c_void),
    set_start_doctype: unsafe extern "C" fn(Parser, Option<StartDoctype>),
    set_encoding: *const c_void,
    default_unknown_encoding: *const c_void,
    set_hash_salt: *const c_void,
    set_reparse_deferral: Option<unsafe extern "C" fn(Parser, u8) -> u8>,
}

const MAGIC: &[u8] = b"pyexpat.expat_CAPI 1.1";

#[derive(Clone, Copy)]
pub struct Api(&'static Capi);
// The table is immutable for the life of the interpreter.
unsafe impl Send for Api {}
unsafe impl Sync for Api {}

pub fn load(py: Python<'_>) -> PyResult<Api> {
    let pointer = unsafe { ffi::PyCapsule_Import(c"pyexpat.expat_CAPI".as_ptr(), 0) };
    if pointer.is_null() {
        return Err(PyErr::fetch(py));
    }
    let capi = unsafe { &*(pointer as *const Capi) };
    let magic = unsafe { std::ffi::CStr::from_ptr(capi.magic) };
    if magic.to_bytes() != MAGIC
        || (capi.size as usize) < std::mem::size_of::<Capi>()
        || capi.major != 2
    {
        return Err(pyo3::exceptions::PyImportError::new_err(
            "incompatible pyexpat capsule",
        ));
    }
    Ok(Api(capi))
}

impl Api {
    pub fn version(self) -> (i32, i32, i32) {
        (self.0.major, self.0.minor, self.0.micro)
    }
}

pub struct Handlers {
    pub start: StartElement,
    pub end: EndElement,
    pub data: CharData,
    pub namespace: StartNamespace,
    pub doctype: StartDoctype,
}

/// Owned parser. `user` must outlive it and is only touched from inside `parse`.
pub struct Xml {
    api: Api,
    raw: Parser,
}
// A parser is used by one thread at a time; releasing the GIL does not change threads.
unsafe impl Send for Xml {}

impl Xml {
    pub fn new(api: Api, user: *mut c_void, handlers: &Handlers) -> Option<Xml> {
        let separator: [c_char; 2] = [b'}' as c_char, 0];
        let raw = unsafe { (api.0.parser_create)(ptr::null(), ptr::null(), separator.as_ptr()) };
        if raw.is_null() {
            return None;
        }
        unsafe {
            (api.0.set_user_data)(raw, user);
            (api.0.set_element)(raw, Some(handlers.start), Some(handlers.end));
            (api.0.set_character_data)(raw, Some(handlers.data));
            (api.0.set_namespace)(raw, Some(handlers.namespace), None);
            (api.0.set_start_doctype)(raw, Some(handlers.doctype));
            // Without this a DOCTYPE could be reported only after later input was buffered.
            if let Some(defer) = api.0.set_reparse_deferral {
                defer(raw, 0);
            }
        }
        Some(Xml { api, raw })
    }

    /// Returns false for malformed input.
    pub fn parse(&mut self, bytes: &[u8], last: bool) -> bool {
        debug_assert!(bytes.len() <= c_int::MAX as usize);
        unsafe {
            (self.api.0.parse)(
                self.raw,
                bytes.as_ptr() as *const c_char,
                bytes.len() as c_int,
                last as c_int,
            ) == 1
        }
    }
}

impl Drop for Xml {
    fn drop(&mut self) {
        unsafe { (self.api.0.parser_free)(self.raw) }
    }
}
