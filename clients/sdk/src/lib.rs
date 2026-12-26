//! Everything the Turul clients know about talking to a Turul server.

pub mod accounts;
pub mod app;
pub mod client;
#[cfg(test)]
mod contract;
pub mod describe;
pub mod error;
pub mod git;
mod http;
pub mod models;
mod page;
pub mod requests;
pub mod server;
pub mod sign_in;
pub mod text;
pub mod tokens;
pub mod typed;

pub use client::{Client, QuestionName};
pub use error::{Error, Kind, Result};
pub use server::Server;
pub use sign_in::{Prompt, Stop};
pub use text::{Secret, Text};
pub use tokens::{KeyringStore, MemoryStore, TokenStore};
