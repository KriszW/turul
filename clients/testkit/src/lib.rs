//! What the client tests share: a scripted server, certificates and scratch space.

mod scratch;
pub mod stub;
pub mod tls;
pub mod turul;

pub use scratch::Scratch;
pub use stub::{Answer, Request, Stub};
pub use tls::Authority;
pub use turul::Turul;
