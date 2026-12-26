//! Signing in on a page that sends its answer to this computer, for providers that offer
//! no codes: the authorization code flow for installed programs, with PKCE.
//!
//! The person opens a short address here, which leads to the provider's long one. Only an
//! answer with the state of this sign-in counts, so no other page can finish it.

use std::io::{ErrorKind, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::time::{Duration, Instant};

use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use sha2::{Digest, Sha256};
use url::Url;
use uuid::Uuid;

use crate::error::{Error, Kind, Result};
use crate::http::{SignInHttp, sign_in_url};
use crate::models::AccountSignIn;
use crate::sign_in::{Prompt, Stop, TokenAnswer, Tokens, refused};
use crate::text::{Secret, Text, clean_line};

const LASTS: Duration = Duration::from_secs(600);
const LOOK: Duration = Duration::from_millis(50);
/// Browsers open connections that they never use, and send every cookie of this computer.
const PATIENCE: Duration = Duration::from_secs(10);
const LONGEST: usize = 64 * 1024;
const MOST: usize = 32;

/// Runs a sign-in on a page until the person has agreed, refused or stopped it.
pub(crate) fn page_sign_in(
    http: &SignInHttp,
    details: &AccountSignIn,
    page: &Text,
    show: &mut dyn FnMut(&Prompt),
    stop: &Stop,
) -> Result<Tokens> {
    let token_url = sign_in_url("token", &details.token_url)?;
    let mut page = sign_in_url("sign-in page", page)?;
    let door = Door::open()?;
    let verifier = format!("{}{}", random(), random());
    let challenge = URL_SAFE_NO_PAD.encode(Sha256::digest(&verifier));
    let client_id = details.client_id.raw();
    page.query_pairs_mut()
        .append_pair("client_id", client_id)
        .append_pair("redirect_uri", &door.address)
        .append_pair("response_type", "code")
        .append_pair("scope", details.scope.raw())
        .append_pair("state", &door.state)
        .append_pair("code_challenge", &challenge)
        .append_pair("code_challenge_method", "S256");
    show(&Prompt {
        page: format!("{}/{}", door.address, door.start).into(),
        code: None,
        direct_page: None,
        lasts: LASTS,
    });
    let code = door.wait(&page, LASTS, stop)?;
    let mut form = vec![
        ("grant_type", "authorization_code"),
        ("code", code.expose()),
        ("code_verifier", &verifier),
        ("redirect_uri", &door.address),
        ("client_id", client_id),
    ];
    if let Some(secret) = &details.client_secret {
        form.push(("client_secret", secret.expose()));
    }
    let answer = TokenAnswer::read(&http.post(&token_url, &form)?)?;
    match answer.error {
        None => answer.tokens(),
        Some(_) => Err(refused(format!("the sign-in failed: {}", answer.reason()))),
    }
}

fn random() -> String {
    Uuid::new_v4().simple().to_string()
}

/// Where the browser of this computer comes to, first to be led to the provider and then
/// with its answer.
struct Door {
    listener: TcpListener,
    /// Without a path, as it was told to the provider.
    address: String,
    start: String,
    state: String,
}

/// What somebody who came to the door gets.
enum Reply {
    To(String),
    Page(u16, &'static str),
}

impl Door {
    fn open() -> Result<Self> {
        let open = || {
            let listener = TcpListener::bind("127.0.0.1:0")?;
            listener.set_nonblocking(true)?;
            let address = format!("http://{}", listener.local_addr()?);
            Ok((listener, address))
        };
        let (listener, address) = open().map_err(|error: std::io::Error| {
            Error::local(format!("the sign-in cannot wait for its answer: {error}"))
        })?;
        Ok(Self {
            listener,
            address,
            start: random(),
            state: random(),
        })
    }

    /// The code that the provider sent for this sign-in.
    fn wait(&self, page: &Url, lasts: Duration, stop: &Stop) -> Result<Secret> {
        let end = Instant::now() + lasts;
        let mut visits: Vec<Visit> = Vec::new();
        loop {
            while let Ok((stream, _)) = self.listener.accept() {
                if stream.set_nonblocking(true).is_ok() {
                    if visits.len() == MOST {
                        visits.remove(0);
                    }
                    visits.push(Visit::new(stream));
                }
            }
            for mut visit in std::mem::take(&mut visits) {
                match visit.asked() {
                    Asked::Waiting => visits.push(visit),
                    Asked::Gone => {}
                    Asked::For(target) => {
                        let (reply, outcome) = self.answer(&target, page);
                        visit.reply(&reply);
                        if let Some(outcome) = outcome {
                            return outcome;
                        }
                    }
                }
            }
            if Instant::now() >= end {
                return Err(Error::new(
                    Kind::NotSignedIn,
                    "sign_in_expired",
                    "nobody finished the sign-in in time",
                ));
            }
            stop.sleep(LOOK)?;
        }
    }

    /// The answer to a visit, and how the sign-in ended if this was its end.
    fn answer(&self, target: &str, page: &Url) -> (Reply, Option<Result<Secret>>) {
        const LOST: &str = "This address belongs to no sign-in that Turul is waiting for.";
        let asked = Url::parse(&self.address).and_then(|here| here.join(target));
        let Some(asked) = asked.ok().filter(|_| target.starts_with('/')) else {
            return (Reply::Page(400, LOST), None);
        };
        if asked.path() == format!("/{}", self.start) {
            return (Reply::To(page.to_string()), None);
        }
        let field = |name: &str| {
            let mut fields = asked.query_pairs();
            fields
                .find(|(key, _)| key == name)
                .map(|(_, value)| value.into_owned())
        };
        if asked.path() != "/" {
            return (Reply::Page(404, LOST), None);
        }
        if field("state").as_deref() != Some(&*self.state) {
            return (Reply::Page(400, LOST), None);
        }
        if let Some(code) = field("code") {
            let done = "Turul has the answer. You can close this page and go back to Turul.";
            return (Reply::Page(200, done), Some(Ok(Secret::new(code))));
        }
        let why = match field("error").as_deref() {
            None => "the sign-in page sent neither a code nor a reason".to_owned(),
            Some("access_denied") => "the sign-in was refused".to_owned(),
            Some(error) => {
                let reason = clean_line(&field("error_description").unwrap_or(error.to_owned()));
                let reason: String = reason.chars().take(300).collect();
                format!("the sign-in failed: {reason}")
            }
        };
        let ended = "The sign-in did not work out. Go back to Turul to see why.";
        (Reply::Page(200, ended), Some(Err(refused(why))))
    }
}

/// One connection of a browser.
struct Visit {
    stream: TcpStream,
    read: Vec<u8>,
    since: Instant,
}

enum Asked {
    Waiting,
    Gone,
    For(String),
}

impl Visit {
    fn new(stream: TcpStream) -> Self {
        Self {
            stream,
            read: Vec::new(),
            since: Instant::now(),
        }
    }

    /// Reads what has arrived, without waiting for more.
    fn asked(&mut self) -> Asked {
        let mut part = [0; 4096];
        loop {
            // The rest has to be read too, or closing would take the answer back.
            if self.read.windows(4).any(|end| end == b"\r\n\r\n") {
                return target(&self.read).map_or(Asked::Gone, Asked::For);
            }
            if self.read.len() > LONGEST || self.since.elapsed() > PATIENCE {
                return Asked::Gone;
            }
            match self.stream.read(&mut part) {
                Ok(0) => return Asked::Gone,
                Ok(count) => self.read.extend(&part[..count]),
                Err(error) if error.kind() == ErrorKind::WouldBlock => return Asked::Waiting,
                Err(error) if error.kind() == ErrorKind::Interrupted => {}
                Err(_) => return Asked::Gone,
            }
        }
    }

    /// Failing is fine: the person looks at Turul to see how the sign-in went.
    fn reply(mut self, reply: &Reply) {
        let (status, extra, text) = match reply {
            Reply::To(page) => ("302 Found", format!("Location: {page}\r\n"), ""),
            Reply::Page(200, text) => ("200 OK", String::new(), *text),
            Reply::Page(404, text) => ("404 Not Found", String::new(), *text),
            Reply::Page(_, text) => ("400 Bad Request", String::new(), *text),
        };
        let body = format!(
            "<!doctype html><html lang=\"en\"><meta charset=\"utf-8\"><title>Turul</title>\
             <p>{text}</p></html>\n"
        );
        let answer = format!(
            "HTTP/1.1 {status}\r\n{extra}Content-Type: text/html; charset=utf-8\r\n\
             Content-Length: {}\r\nContent-Security-Policy: default-src 'none'\r\n\
             Referrer-Policy: no-referrer\r\nCache-Control: no-store\r\n\
             Connection: close\r\n\r\n{body}",
            body.len()
        );
        let send = |stream: &mut TcpStream| {
            stream.set_nonblocking(false)?;
            stream.set_write_timeout(Some(Duration::from_secs(2)))?;
            stream.write_all(answer.as_bytes())
        };
        let _ = send(&mut self.stream);
    }
}

/// The path and query of a request for a page.
fn target(request: &[u8]) -> Option<String> {
    let line = request.split(|byte| *byte == b'\r').next()?;
    let mut words = std::str::from_utf8(line).ok()?.split(' ');
    let (method, target) = (words.next()?, words.next()?);
    (method == "GET").then(|| target.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    const PAGE: &str = "https://login.example/page?prompt=consent";

    fn ask(door: &Door, request: &str) -> TcpStream {
        let mut stream =
            TcpStream::connect(door.address.trim_start_matches("http://")).expect("it is open");
        stream.write_all(request.as_bytes()).expect("it reads");
        stream
    }

    fn get(door: &Door, target: &str) -> TcpStream {
        ask(
            door,
            &format!("GET {target} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"),
        )
    }

    fn told(mut stream: TcpStream) -> String {
        let mut answer = String::new();
        let _ = stream.read_to_string(&mut answer);
        answer
    }

    fn wait(door: &Door, millis: u64) -> Result<Secret> {
        let page = Url::parse(PAGE).unwrap();
        door.wait(&page, Duration::from_millis(millis), &Stop::default())
    }

    #[test]
    fn only_the_answer_to_this_sign_in_ends_it() {
        let door = Door::open().unwrap();
        // Connections that say nothing, or never finish, hold nobody up.
        let idle = [ask(&door, ""), ask(&door, "GET /?code=half")];
        let (start, state) = (&door.start, &door.state);
        let strangers = [
            ("/", "400"),
            ("/?code=theirs", "400"),
            ("/?code=theirs&state=guess", "400"),
            ("/favicon.ico", "404"),
            (&*format!("/elsewhere?code=theirs&state={state}"), "404"),
            ("//evil.example/", "400"),
        ]
        .map(|(target, status)| (get(&door, target), status));
        let post = ask(
            &door,
            &format!("POST /?code=x&state={state} HTTP/1.1\r\n\r\n"),
        );
        let led = get(&door, &format!("/{start}"));
        assert_eq!(wait(&door, 300).unwrap_err().code, "sign_in_expired");
        for (stream, status) in strangers {
            let told = told(stream);
            assert!(told.starts_with(&format!("HTTP/1.1 {status}")), "{told}");
        }
        assert_eq!(told(post), "");
        let led = told(led);
        assert!(led.starts_with("HTTP/1.1 302"), "{led}");
        assert!(led.contains(&format!("\r\nLocation: {PAGE}\r\n")), "{led}");

        let right = get(&door, &format!("/?state={state}&code=4%2F0Ab_c&scope=mail"));
        assert_eq!(wait(&door, 5000).unwrap().expose(), "4/0Ab_c");
        let told = told(right);
        assert!(told.contains("200 OK") && told.contains("go back to Turul"));
        assert!(!told.contains("0Ab_c"), "{told}");
        drop(idle);
    }

    #[test]
    fn a_page_that_refuses_says_why() {
        let door = Door::open().unwrap();
        for (answer, why) in [
            ("error=access_denied", "the sign-in was refused"),
            ("error=invalid_scope", "failed: invalid_scope"),
            (
                "error=x&error_description=not%1b%5B2J+here",
                "failed: not\u{fffd}[2J here",
            ),
            ("scope=mail", "neither a code nor a reason"),
        ] {
            let state = &door.state;
            let visit = get(&door, &format!("/?{answer}&state={state}"));
            let error = wait(&door, 5000).unwrap_err();
            assert_eq!(error.kind, Kind::Denied);
            assert!(error.message.contains(why), "{error}");
            assert!(told(visit).contains("did not work out"));
        }
    }

    #[test]
    fn a_browser_may_bring_many_cookies_but_not_endless_ones() {
        let door = Door::open().unwrap();
        let state = &door.state;
        let line = format!("GET /?code=c&state={state} HTTP/1.1\r\nCookie: ");
        let mut endless = ask(&door, &line);
        let sent = std::thread::spawn(move || while endless.write_all(&[b'a'; 4096]).is_ok() {});
        assert_eq!(wait(&door, 1000).unwrap_err().code, "sign_in_expired");
        sent.join().unwrap();
        let _many = ask(&door, &format!("{line}{}\r\n\r\n", "a".repeat(20_000)));
        assert_eq!(wait(&door, 5000).unwrap().expose(), "c");
    }

    #[test]
    fn stopping_ends_the_waiting() {
        let door = Door::open().unwrap();
        let stop = Stop::default();
        stop.stop();
        let page = Url::parse(PAGE).unwrap();
        let error = door.wait(&page, LASTS, &stop).unwrap_err();
        assert_eq!(error.kind, Kind::Stopped);
    }
}
