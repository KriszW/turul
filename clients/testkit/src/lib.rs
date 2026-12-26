//! What the client tests share: a scripted server, certificates and scratch space.

pub mod browser;
pub mod lab;
pub mod program;
pub mod questions;
mod repository;
mod scratch;
pub mod stub;
mod terminal;
pub mod tls;
pub mod turul;

pub use lab::Lab;
pub use program::Program;
pub use repository::Repository;
pub use scratch::Scratch;
pub use stub::{Answer, Request, Stub};
pub use terminal::Terminal;
pub use tls::Authority;
pub use turul::Turul;
