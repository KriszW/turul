//! What a person's browser does on a sign-in page that sends its answer to this computer.

use std::io::{Read, Write};
use std::net::TcpStream;
use std::time::Duration;

/// An answer to one request.
pub struct Visited {
    pub status: u16,
    /// Where it leads.
    pub location: Option<String>,
    pub body: String,
}

impl Visited {
    pub(crate) fn read(answer: &str) -> Self {
        let (head, body) = answer.split_once("\r\n\r\n").expect("an HTTP answer");
        let status = head.split(' ').nth(1).and_then(|text| text.parse().ok());
        let mut fields = head.lines().filter_map(|line| line.split_once(": "));
        let location = fields.find(|(name, _)| name.eq_ignore_ascii_case("location"));
        Self {
            status: status.expect("an HTTP status"),
            location: location.map(|(_, address)| address.to_owned()),
            body: body.to_owned(),
        }
    }
}

/// Asks for a page that is not encrypted.
#[track_caller]
pub fn visit(address: &str) -> Visited {
    let rest = address.strip_prefix("http://").expect("a plain address");
    let (host, path) = rest.split_once('/').expect("an address has a path");
    let mut stream = TcpStream::connect(host).unwrap_or_else(|error| panic!("{host}: {error}"));
    let patience = Some(Duration::from_secs(20));
    stream.set_read_timeout(patience).expect("it can be set");
    write!(
        stream,
        "GET /{path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n"
    )
    .expect("somebody reads");
    let mut answer = String::new();
    stream
        .read_to_string(&mut answer)
        .expect("somebody answers");
    Visited::read(&answer)
}

/// Opens a page, goes wherever it leads and returns what is there in the end.
#[track_caller]
pub fn browse(address: &str) -> String {
    let mut found = visit(address);
    for _ in 0..5 {
        match &found.location {
            Some(address) => found = visit(address),
            None => return found.body,
        }
    }
    panic!("{address} leads nowhere");
}

/// The address on this computer where a sign-in without a code starts.
pub fn start(shown: &str) -> Option<&str> {
    let words = shown.split(|c: char| c.is_whitespace() || c == '"');
    words.into_iter().find(|word| {
        let place = word.strip_prefix("http://127.0.0.1:");
        let path = place.and_then(|place| place.split_once('/'));
        path.is_some_and(|(_, path)| {
            path.len() == 32 && path.bytes().all(|byte| byte.is_ascii_hexdigit())
        })
    })
}
