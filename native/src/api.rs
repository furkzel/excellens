//! Immutable records returned to Python.

use std::sync::Mutex;

use pyo3::prelude::*;
use pyo3::types::PyTuple;

use crate::Reservation;

#[pyclass(frozen, get_all)]
pub struct Candidate {
    pub candidate_id: String,
    pub sheet_id: String,
    pub state: String,
    pub rows: u64,
    pub cells: u64,
    pub nodes: u64,
    pub hidden_rows: bool,
    pub hidden_columns: Py<PyTuple>,
    pub merges: Py<PyTuple>,
    pub dimension: Option<String>,
    pub tables: Vec<String>,
    pub widths: std::collections::BTreeMap<u32, f64>,
    pub rules: Vec<(String, String, String)>,
    pub max_row: u32,
    pub max_col: u32,
    pub populated: u64,
    pub shared_refs: u64,
    pub warnings: Py<PyTuple>,
}

#[pyclass(frozen, get_all, name = "Result")]
pub struct ReadResult {
    pub job_id: String,
    pub generation: u64,
    pub revision: u64,
    pub scope: String,
    pub coverage: String,
    pub inspected: u64,
    pub eligible: Option<u64>,
    pub truncation: Option<String>,
    pub warnings: Py<PyTuple>,
    pub data: Py<PyAny>,
    pub next_cursor: Option<Py<PyAny>>,
}

/// Holds the budget for one batch until released or collected.
#[pyclass(frozen)]
pub struct Lease {
    #[pyo3(get)]
    pub(crate) result: Py<ReadResult>,
    pub(crate) memory: Mutex<Option<Reservation>>,
}

#[pymethods]
impl Lease {
    fn release(&self) {
        let memory = self.memory.lock().unwrap_or_else(|p| p.into_inner()).take();
        drop(memory);
    }
}
