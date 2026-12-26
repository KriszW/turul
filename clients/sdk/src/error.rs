//! Failures, sorted by what the person can do about them.

use std::fmt;

use crate::text::{Text, clean_line};

pub type Result<T, E = Error> = std::result::Result<T, E>;

/// What went wrong, as far as it matters to whoever has to react.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Kind {
    /// The request itself is wrong.
    Invalid,
    /// There is no valid sign-in for this server.
    NotSignedIn,
    /// The person is known but may not do this.
    Denied,
    NotFound,
    /// Not possible in the current state, for example cancelling a finished question.
    Conflict,
    /// The server no longer keeps what was asked for.
    Expired,
    /// The server, or something it needs, cannot be reached or did not answer in time.
    Unavailable,
    /// The answer does not follow the contract.
    Protocol,
    /// The person stopped it.
    Stopped,
    /// Something on this computer, such as Git or the keyring.
    Local,
}

/// A failure with a message that is safe to show.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Error {
    pub kind: Kind,
    /// The server's code, or a code of the same style for failures on this side.
    pub code: Text,
    pub message: Text,
}

impl Error {
    pub fn new(kind: Kind, code: &str, message: impl AsRef<str>) -> Self {
        Self {
            kind,
            code: clean_line(code).into(),
            message: clean_line(message.as_ref()).into(),
        }
    }

    pub fn invalid(message: impl AsRef<str>) -> Self {
        Self::new(Kind::Invalid, "invalid", message)
    }

    pub fn not_signed_in(message: impl AsRef<str>) -> Self {
        Self::new(Kind::NotSignedIn, "unauthenticated", message)
    }

    pub fn unavailable(message: impl AsRef<str>) -> Self {
        Self::new(Kind::Unavailable, "unavailable", message)
    }

    pub fn protocol(message: impl AsRef<str>) -> Self {
        Self::new(Kind::Protocol, "protocol", message)
    }

    pub fn local(message: impl AsRef<str>) -> Self {
        Self::new(Kind::Local, "local", message)
    }

    pub fn stopped() -> Self {
        Self::new(Kind::Stopped, "stopped", "stopped")
    }

    /// A failure the server reported.
    pub(crate) fn from_server(status: u16, code: &str, message: &str) -> Self {
        let kind = match status {
            400 | 413 | 422 => Kind::Invalid,
            401 => Kind::NotSignedIn,
            403 => Kind::Denied,
            404 => Kind::NotFound,
            408 | 429 | 500.. => Kind::Unavailable,
            409 => Kind::Conflict,
            410 => Kind::Expired,
            _ => Kind::Protocol,
        };
        Self::new(kind, code, message)
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for Error {}
