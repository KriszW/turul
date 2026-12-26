//! Journeys through a real Turul server: the lab of this repository.
//!
//! `TURUL_TEST_LAB_URL` names a running lab. These tests change how its simulated systems
//! behave and which accounts its people have linked, and put the systems back afterwards.

use std::io::{Read, Write};
use std::net::{Shutdown, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use rustls::pki_types::ServerName;
use rustls::{ClientConfig, ClientConnection, StreamOwned};
use serde_json::{Value, json};

use crate::browser::{self, Visited, visit};
use crate::program::Running;
use crate::{Program, Repository, tls};

/// The address of the lab. Without it, these tests are ignored.
pub const LAB: &str = "TURUL_TEST_LAB_URL";
/// The state directory of a lab that was started with `--state`.
pub const LAB_STATE: &str = "TURUL_TEST_LAB_STATE";

static TURN: Mutex<()> = Mutex::new(());

/// The running lab. Tests take turns, because they change it.
pub struct Lab {
    url: String,
    simulator: String,
    state: PathBuf,
    trust: Arc<ClientConfig>,
    _turn: MutexGuard<'static, ()>,
}

pub fn is_on() -> bool {
    std::env::var_os(LAB).is_some_and(|url| !url.is_empty())
}

impl Lab {
    /// Waits for its turn and puts the simulated systems back to how they start.
    pub fn start() -> Self {
        let url = std::env::var(LAB).unwrap_or_else(|_| panic!("set {LAB} to a running lab"));
        let turn = TURN.lock().unwrap_or_else(PoisonError::into_inner);
        let state = std::env::var_os(LAB_STATE).map_or_else(
            || PathBuf::from(concat!(env!("CARGO_MANIFEST_DIR"), "/../../lab/.state")),
            PathBuf::from,
        );
        let state = std::path::absolute(state).expect("the state has a path");
        let ca_file = state.join("tls").join("ca.pem");
        let pem = std::fs::read(&ca_file)
            .unwrap_or_else(|error| panic!("{}: {error}; is the lab running?", ca_file.display()));
        let mut lab = Self {
            url: url.trim_end_matches('/').to_owned(),
            simulator: String::new(),
            state,
            trust: tls::client(&pem),
            _turn: turn,
        };
        let about = lab.fetch("GET", &format!("{}/v1/auth", lab.url), "", "");
        let about: Value = serde_json::from_str(&about).expect("the server answers with JSON");
        let issuer = about["issuer"].as_str().expect("people sign in with OIDC");
        lab.simulator = issuer
            .strip_suffix("/oidc")
            .expect("it is the lab")
            .to_owned();
        lab.calm();
        lab
    }

    fn calm(&self) {
        self.control("reset", &json!({}));
        self.grant("engineers");
    }

    pub fn url(&self) -> &str {
        &self.url
    }

    pub fn ca_file(&self) -> String {
        let path = self.state.join("tls").join("ca.pem");
        path.to_string_lossy().into_owned()
    }

    /// A program that is set up for the lab. Nobody is signed in.
    pub fn program(&self, file: &str) -> Program {
        let mut program = Program::new(file, &self.url);
        program.set("TURUL_CA_FILE", &self.ca_file());
        program
    }

    /// Changes how the simulated systems behave.
    pub fn control(&self, action: &str, body: &Value) {
        let address = format!("{}/control/{action}", self.simulator);
        self.fetch("POST", &address, "application/json", &body.to_string());
    }

    /// The paths that the simulated systems were asked for.
    pub fn requests(&self, path: &str) -> Vec<String> {
        let address = format!("{}/control/requests?path={path}", self.simulator);
        let requests: Value =
            serde_json::from_str(&self.fetch("GET", &address, "", "")).expect("a list");
        let requests = requests.as_array().expect("a list");
        let address = |request: &Value| request["url"].as_str().map(str::to_owned);
        requests.iter().filter_map(address).collect()
    }

    /// Lets only the people in this group use anything.
    pub fn grant(&self, group: &str) {
        let path = self.state.join("grants.yaml");
        let old = std::fs::read_to_string(&path).expect("the lab has grants");
        let mut lines: Vec<_> = old.lines().map(str::to_owned).collect();
        for line in &mut lines {
            if let Some(place) = line.find("group: ") {
                line.replace_range(place + "group: ".len().., group);
            }
        }
        let new = self.state.join("grants.test");
        std::fs::write(&new, lines.join("\n") + "\n").expect("the grants can be written");
        // The server may be reading, and then Windows does not let anybody replace the file.
        for _ in 0..50 {
            if std::fs::rename(&new, &path).is_ok() {
                return;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        panic!("the grants cannot be replaced");
    }

    /// Visits the page that a client shows and agrees as `user`, to its code if there is
    /// one. An empty name refuses.
    #[track_caller]
    pub fn agree(&self, shown: &str, user: &str) {
        if let Some(start) = browser::start(shown) {
            let page = visit(start).location.expect("it leads to the provider");
            assert!(page.starts_with(&self.simulator), "{page}");
            let kind = "application/x-www-form-urlencoded";
            let agreed = self.send("POST", &page, kind, &format!("user={user}"));
            let back = agreed.location.expect("it leads back");
            let done = visit(&back);
            assert_eq!(done.status, 200, "{}", done.body);
            return;
        }
        let page = format!("{}/approve", self.simulator);
        assert!(shown.contains(&page), "no page in {shown:?}");
        let code = code(shown).unwrap_or_else(|| panic!("no code in {shown:?}"));
        self.fetch(
            "POST",
            &page,
            "application/x-www-form-urlencoded",
            &format!("user_code={code}&user={user}"),
        );
    }

    /// A new program with somebody signed in.
    #[track_caller]
    pub fn signed_in(&self, file: &str, user: &str) -> Program {
        let program = self.program(file);
        self.sign_in(&program, user);
        program
    }

    /// Signs somebody in. Whatever this person had linked before is forgotten.
    #[track_caller]
    pub fn sign_in(&self, program: &Program, user: &str) {
        let mut login = program.start(&["login"]);
        self.agree(&login.says("Waiting for you"), user);
        login.finish().ends(0);
        let accounts = program.run(&["accounts", "--json"]).ends(0).json();
        let accounts = accounts.as_array().expect("a list");
        let linked = accounts.iter().filter(|account| account["linked"] == true);
        let names: Vec<_> = linked.filter_map(|found| found["name"].as_str()).collect();
        if !names.is_empty() {
            let unlink: Vec<_> = ["accounts", "unlink"].into_iter().chain(names).collect();
            program.run(&unlink).ends(0);
        }
    }

    /// Links every account that is missing, or only the named ones.
    #[track_caller]
    pub fn link(&self, program: &Program, user: &str, names: &[&str]) {
        let accounts = program.run(&["accounts", "--json"]).ends(0).json();
        let wanted = |account: &&Value| {
            let name = account["name"].as_str().expect("accounts have names");
            account["linked"] == false && (names.is_empty() || names.contains(&name))
        };
        let accounts = accounts.as_array().expect("a list").iter().filter(wanted);
        let (typed, by_page): (Vec<_>, Vec<_>) =
            accounts.partition(|account| account["sign_in"].is_null());
        let name = |account: &Value| account["name"].as_str().map(str::to_owned);

        let names: Vec<_> = by_page.into_iter().filter_map(name).collect();
        if !names.is_empty() {
            let names = names.iter().map(String::as_str);
            let arguments: Vec<_> = ["accounts", "link"].into_iter().chain(names).collect();
            let mut link = program.start(&arguments);
            self.agree_to_all(&mut link, user);
            link.finish().ends(0);
        }
        for name in typed.into_iter().filter_map(name) {
            let credential = credential(&name, user);
            let ran = program.run_with(&["accounts", "link", &name], &credential);
            ran.ends(0);
        }
    }

    /// Agrees to each sign-in that a program shows, until it ends. Returns how many.
    #[track_caller]
    pub fn agree_to_all(&self, running: &mut Running, user: &str) -> usize {
        let mut agreed = 0;
        while let Some(said) = running.says_again("Waiting for you", agreed + 1) {
            // The part after the last page that was agreed to.
            let shown = said.split("Waiting for you").nth(agreed);
            self.agree(shown.expect("it was said"), user);
            agreed += 1;
        }
        agreed
    }

    /// Agrees to every sign-in that a window shows, until the window is done with them.
    #[track_caller]
    pub fn agree_until(
        &self,
        user: &str,
        mut screen: impl FnMut() -> String,
        done: impl Fn(&str) -> bool,
    ) {
        let mut agreed = String::new();
        // A window may be read while it is drawn, or between two sign-ins.
        let mut quiet = 0;
        let mut shown = String::new();
        let start = Instant::now();
        while quiet < 6 {
            assert!(
                start.elapsed() < Duration::from_secs(90),
                "never done with the sign-ins:\n{shown}"
            );
            std::thread::sleep(Duration::from_millis(250));
            shown = screen();
            let asked = browser::start(&shown).or_else(|| code(&shown));
            if let Some(asked) = asked.filter(|asked| *asked != agreed) {
                self.agree(&shown, user);
                agreed = asked.to_owned();
            }
            quiet = if done(&shown) { quiet + 1 } else { 0 };
        }
    }

    /// What the lab has at an address.
    #[track_caller]
    fn fetch(&self, method: &str, address: &str, kind: &str, body: &str) -> String {
        let answer = self.send(method, address, kind, body);
        let is_good = (200..300).contains(&answer.status);
        assert!(is_good, "{method} {address}: {}", answer.body);
        answer.body
    }

    /// One request, and what came back. The lab is close and simple, so nothing more is needed.
    #[track_caller]
    fn send(&self, method: &str, address: &str, kind: &str, body: &str) -> Visited {
        let rest = address.strip_prefix("https://").expect("the lab has TLS");
        let (host, path) = rest.split_once('/').expect("an address has a path");
        let name = host.rsplit_once(':').map_or(host, |(name, _)| name);
        let name = ServerName::try_from(name.to_owned()).expect("the lab has a name");
        let session = ClientConnection::new(Arc::clone(&self.trust), name).expect("TLS starts");
        let socket = TcpStream::connect(host)
            .unwrap_or_else(|error| panic!("{host}: {error}; is the lab running?"));
        let mut stream = StreamOwned::new(session, socket);
        write!(
            stream,
            "{method} /{path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\
             Content-Type: {kind}\r\nContent-Length: {}\r\n\r\n{body}",
            body.len()
        )
        .expect("the lab reads");
        let mut answer = Vec::new();
        // Python closes without the goodbye of TLS, which is an error only for `rustls`.
        let _ = stream.read_to_end(&mut answer);
        Visited::read(&String::from_utf8(answer).expect("the lab answers with text"))
    }

    /// A way to the server that can be cut.
    pub fn relay(&self) -> Relay {
        Relay::start(self.url.trim_start_matches("https://"))
    }
}

impl Drop for Lab {
    fn drop(&mut self) {
        if !std::thread::panicking() {
            self.calm();
        }
    }
}

const SHOP: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../../lab/shop/orders");

/// A file of the order service, such as `main/src/Topics.cs`.
pub fn shop_file(path: &str) -> String {
    let path = Path::new(SHOP).join(path);
    std::fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

/// A local repository with the main branch of the order service. The revisions of the lab
/// are not its commits, so use `main` and `main` to review what is not committed.
pub fn shop() -> Repository {
    let main = Path::new(SHOP).join("main");
    let mut folders = vec![main.clone()];
    let mut files = Vec::new();
    while let Some(folder) = folders.pop() {
        for entry in std::fs::read_dir(&folder).expect("the shop is there") {
            let path = entry.expect("it can be listed").path();
            if path.is_dir() {
                folders.push(path);
                continue;
            }
            let name = path.strip_prefix(&main).expect("it is inside");
            let name = name.to_string_lossy().replace('\\', "/");
            files.push((name.clone(), shop_file(&format!("main/{name}"))));
        }
    }
    let files: Vec<_> = files
        .iter()
        .map(|(name, text)| (name.as_str(), text.as_str()))
        .collect();
    Repository::new(&files)
}

/// What people type for the accounts that have no sign-in page.
pub fn credential(account: &str, user: &str) -> String {
    match account {
        "aws" => format!("sim-{user}-aws-token\nsimulated-aws-secret\nsimulated-session\n"),
        "suppliers" => format!("{user}\nsim-{user}-imap-token\n"),
        _ => format!("sim-{user}-anthropic-token\n"),
    }
}

/// The code of a device sign-in, such as `1A2B-3C4D`.
fn code(shown: &str) -> Option<&str> {
    let is_code = |word: &&str| {
        let halves = word.split_once('-');
        halves.is_some_and(|(first, second)| {
            [first, second]
                .iter()
                .all(|half| half.len() == 4 && half.bytes().all(|b| b.is_ascii_hexdigit()))
        })
    };
    let apart = |c: char| !c.is_ascii_alphanumeric() && c != '-';
    shown.split(apart).find(is_code)
}

/// Passes bytes on to the server until somebody cuts it. The certificate still fits,
/// because it names the address and not the port.
pub struct Relay {
    pub url: String,
    is_cut: Arc<AtomicBool>,
    connections: Arc<Mutex<Vec<TcpStream>>>,
}

impl Relay {
    fn start(server: &str) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").expect("a port is free");
        let address = listener.local_addr().expect("a listener has an address");
        let is_cut = Arc::new(AtomicBool::new(false));
        let connections = Arc::new(Mutex::new(Vec::new()));
        let relay = Self {
            url: format!("https://{address}"),
            is_cut: Arc::clone(&is_cut),
            connections: Arc::clone(&connections),
        };
        let server = server.to_owned();
        std::thread::spawn(move || {
            for client in listener.incoming().map_while(Result::ok) {
                if is_cut.load(Ordering::Relaxed) {
                    let _ = client.shutdown(Shutdown::Both);
                    continue;
                }
                let server = TcpStream::connect(&server).expect("the lab is running");
                let copy = |stream: &TcpStream| stream.try_clone().expect("sockets can be shared");
                let mut open = connections.lock().unwrap_or_else(PoisonError::into_inner);
                open.extend([copy(&client), copy(&server)]);
                for (mut from, mut to) in [(copy(&client), copy(&server)), (server, client)] {
                    std::thread::spawn(move || {
                        let _ = std::io::copy(&mut from, &mut to);
                        let _ = to.shutdown(Shutdown::Write);
                    });
                }
            }
        });
        relay
    }

    /// Ends every connection and refuses new ones.
    pub fn cut(&self) {
        self.is_cut.store(true, Ordering::Relaxed);
        let mut open = self
            .connections
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        for connection in open.drain(..) {
            let _ = connection.shutdown(Shutdown::Both);
        }
    }

    pub fn mend(&self) {
        self.is_cut.store(false, Ordering::Relaxed);
    }
}

/// Waits for something that takes a moment.
#[track_caller]
pub fn until(what: &str, seconds: u64, mut holds: impl FnMut() -> bool) {
    let start = Instant::now();
    while !holds() {
        assert!(
            start.elapsed() < Duration::from_secs(seconds),
            "never {what}"
        );
        std::thread::sleep(Duration::from_millis(250));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_code_is_found_among_other_words() {
        let shown = "open https://127.0.0.1:9443/approve and enter the code 1A2B-3C4D\nWaiting";
        assert_eq!(code(shown), Some("1A2B-3C4D"));
        assert_eq!(code("no-code here, 12-34"), None);
        let start = "http://127.0.0.1:50123/0123456789abcdef0123456789ABCDEF";
        assert_eq!(browser::start(&format!("open {start} on")), Some(start));
        assert_eq!(browser::start("open http://127.0.0.1:50123/login on"), None);
    }
}
