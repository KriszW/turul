//! Everything the Turul clients know about talking to a Turul server.

#[cfg(test)]
mod contract;
pub mod error;
pub mod models;
pub mod requests;
pub mod text;

pub use error::{Error, Kind, Result};
pub use text::{Secret, Text};
