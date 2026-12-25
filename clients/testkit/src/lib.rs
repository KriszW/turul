//! What the client tests share: a scripted server, certificates and scratch space.

mod repository;
mod scratch;
pub mod stub;
pub mod tls;
pub mod turul;

pub use repository::Repository;
pub use scratch::Scratch;
pub use stub::{Answer, Request, Stub};
pub use tls::Authority;
pub use turul::Turul;
