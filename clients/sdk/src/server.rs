//! Which server to talk to, and how it proves that it is the right one.

use std::net::IpAddr;
use std::path::Path;
use std::sync::Arc;

use ureq::tls::{Certificate, PemItem, parse_pem};
use url::{Host, Url};

use crate::error::{Error, Result};
use crate::text::clean_line;

pub const SERVER_VARIABLE: &str = "TURUL_SERVER";
pub const CA_VARIABLE: &str = "TURUL_CA_FILE";

/// The address of a Turul server, with the certificates that may vouch for it.
#[derive(Clone, Debug)]
pub struct Server {
    origin: String,
    pub(crate) loopback: bool,
    pub(crate) roots: Option<Arc<Vec<Certificate<'static>>>>,
}

impl Server {
    /// `address` names a host, optionally with a scheme and a port. With `ca_file`, only
    /// certificates from that file can vouch for the server.
    pub fn new(address: &str, ca_file: Option<&Path>) -> Result<Self> {
        let address = address.trim();
        let whole = if address.contains("://") {
            address.to_owned()
        } else {
            format!("https://{address}")
        };
        let wrong = |why: &str| {
            Error::invalid(format!(
                "the server address \"{}\" {why}",
                clean_line(address)
            ))
        };
        let url = Url::parse(&whole).map_err(|_| wrong("is not a web address"))?;
        // An address with a password must not be repeated.
        if !url.username().is_empty() || url.password().is_some() {
            return Err(Error::invalid(
                "the server address must not contain a user name or password",
            ));
        }
        if !matches!(url.path(), "" | "/") || url.query().is_some() || url.fragment().is_some() {
            return Err(wrong("must end after the host and port"));
        }
        let loopback = check_scheme(&url).map_err(wrong)?;
        Ok(Self {
            origin: url.origin().ascii_serialization(),
            loopback,
            roots: ca_file.map(read_roots).transpose()?,
        })
    }

    /// Scheme, host and port. Stored sign-ins belong to it.
    pub fn origin(&self) -> &str {
        &self.origin
    }
}

/// Accepts HTTPS everywhere and plain HTTP only on this computer. Tells whether the
/// address is on this computer.
pub(crate) fn check_scheme(url: &Url) -> Result<bool, &'static str> {
    let loopback = match url.host() {
        Some(Host::Domain(name)) => name == "localhost",
        Some(Host::Ipv4(address)) => IpAddr::from(address).is_loopback(),
        Some(Host::Ipv6(address)) => IpAddr::from(address).is_loopback(),
        None => return Err("names no host"),
    };
    match url.scheme() {
        "https" => Ok(loopback),
        "http" if loopback => Ok(true),
        "http" => Err("needs https; plain http is only accepted for this computer"),
        _ => Err("is not a web address"),
    }
}

fn read_roots(path: &Path) -> Result<Arc<Vec<Certificate<'static>>>> {
    let name = clean_line(&path.display().to_string());
    let content = std::fs::read(path)
        .map_err(|error| Error::invalid(format!("the CA file {name} cannot be read: {error}")))?;
    let mut roots = Vec::new();
    for item in parse_pem(&content) {
        match item {
            Ok(PemItem::Certificate(certificate)) => roots.push(certificate),
            Ok(_) => {}
            Err(_) => {
                return Err(Error::invalid(format!(
                    "the CA file {name} is not a valid PEM file"
                )));
            }
        }
    }
    if roots.is_empty() {
        return Err(Error::invalid(format!(
            "the CA file {name} contains no certificate"
        )));
    }
    Ok(Arc::new(roots))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn origin(address: &str) -> String {
        Server::new(address, None).unwrap().origin
    }

    #[test]
    fn an_address_becomes_an_origin() {
        assert_eq!(origin("turul.example"), "https://turul.example");
        assert_eq!(
            origin(" https://Turul.Example:443/ "),
            "https://turul.example"
        );
        assert_eq!(origin("turul.example:8443"), "https://turul.example:8443");
        assert_eq!(origin("localhost:9444"), "https://localhost:9444");
    }

    #[test]
    fn plain_http_is_only_for_this_computer() {
        for address in [
            "http://localhost:1",
            "http://127.0.0.1:1",
            "http://127.9.9.9",
            "http://[::1]:1",
        ] {
            assert!(Server::new(address, None).is_ok(), "{address}");
        }
        for address in [
            "http://turul.example",
            "http://localhost.example",
            "http://127.0.0.1.example",
            "http://10.0.0.1",
            "http://0.0.0.0",
            "http://[::2]",
        ] {
            let error = Server::new(address, None).unwrap_err();
            assert!(error.message.contains("https"), "{address}: {error}");
        }
    }

    #[test]
    fn anything_but_an_origin_is_refused() {
        for address in [
            "",
            "https://",
            "https://a/b",
            "https://a?b",
            "https://a#b",
            "ftp://a",
            "file:///etc/passwd",
            "a b",
        ] {
            assert!(Server::new(address, None).is_err(), "{address}");
        }
        let error = Server::new("https://me:hunter2@a", None).unwrap_err();
        assert!(!error.message.contains("hunter2"));
    }

    #[test]
    fn a_ca_file_must_hold_certificates() {
        let missing = Server::new("a", Some(Path::new("does/not/exist.pem"))).unwrap_err();
        assert!(missing.message.contains("cannot be read"));
        let scratch = turul_testkit::Scratch::new("ca");
        let empty = scratch.write("empty.pem", "nothing here");
        let error = Server::new("a", Some(&empty)).unwrap_err();
        assert!(error.message.contains("no certificate"), "{error}");
        let good = scratch.write("ca.pem", turul_testkit::Authority::new().pem());
        assert!(Server::new("a", Some(&good)).is_ok());
    }
}
