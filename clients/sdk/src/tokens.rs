//! Where sign-ins are kept: only in the keyring of the operating system.

use std::collections::HashMap;
use std::fs::File;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use jiff::Timestamp;
use keyring_core::api::CredentialStore;
use keyring_core::{Entry, Error as KeyringError};
use serde::{Deserialize, Serialize};

use crate::error::{Error, Kind, Result};
use crate::text::{Secret, clean_line};

/// Names the keyring service, so that tests never meet a person's real sign-in.
pub const SERVICE_VARIABLE: &str = "TURUL_KEYRING_SERVICE";
const SERVICE: &str = "turul";

/// A sign-in to one Turul server.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Session {
    pub access_token: Secret,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub expires_at: Option<Timestamp>,
    /// How to get the next access token. Missing when the token was typed.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub renewal: Option<Renewal>,
}

/// A refresh token with the only place it may be sent to.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Renewal {
    pub refresh_token: Secret,
    pub token_url: String,
    pub client_id: String,
    pub scope: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub revocation_url: Option<String>,
}

impl Session {
    /// True when the access token lasts at least `margin` longer.
    pub fn lasts(&self, margin: Duration) -> bool {
        self.expires_at
            .is_none_or(|end| Timestamp::now() + margin < end)
    }
}

/// Keeps one sign-in per server.
pub trait TokenStore: Send + Sync {
    fn load(&self, server: &str) -> Result<Option<Session>>;
    fn save(&self, server: &str, session: &Session) -> Result<()>;
    /// Tells whether there was anything to delete.
    fn delete(&self, server: &str) -> Result<bool>;
    /// Keeps other clients from changing the sign-in until the guard is dropped.
    /// Renewing twice with one refresh token can end the whole sign-in.
    fn lock(&self, server: &str) -> Result<Guard<'_>>;
}

/// Held while a sign-in is changed.
#[allow(dead_code, reason = "only held, never read")]
pub enum Guard<'a> {
    Process(MutexGuard<'a, ()>),
    Computer(File),
}

// --- in memory -------------------------------------------------------------------------

/// Forgets everything when the process ends.
#[derive(Default)]
pub struct MemoryStore {
    sessions: Mutex<HashMap<String, Session>>,
    changing: Mutex<()>,
}

impl MemoryStore {
    fn sessions(&self) -> MutexGuard<'_, HashMap<String, Session>> {
        self.sessions.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl TokenStore for MemoryStore {
    fn load(&self, server: &str) -> Result<Option<Session>> {
        Ok(self.sessions().get(server).cloned())
    }

    fn save(&self, server: &str, session: &Session) -> Result<()> {
        self.sessions().insert(server.to_owned(), session.clone());
        Ok(())
    }

    fn delete(&self, server: &str) -> Result<bool> {
        Ok(self.sessions().remove(server).is_some())
    }

    fn lock(&self, _: &str) -> Result<Guard<'_>> {
        let guard = self.changing.lock();
        Ok(Guard::Process(
            guard.unwrap_or_else(PoisonError::into_inner),
        ))
    }
}

// --- the system keyring ----------------------------------------------------------------

/// Windows keeps at most 2560 bytes per entry, and tokens are often longer.
const PART: usize = 2400;
/// Nobody's tokens are this long, so a damaged entry cannot make us read on and on.
const MOST_PARTS: usize = 40;

/// The Windows Credential Manager, the macOS Keychain or the Secret Service.
///
/// A sign-in is JSON cut into parts. The entry named after the server holds the first
/// part and says which others belong to it. It is written last, so a reader finds either
/// the old sign-in or the new one.
pub struct KeyringStore {
    store: Arc<CredentialStore>,
    service: String,
    locks: PathBuf,
}

impl KeyringStore {
    /// Opens the keyring of the person who runs this program.
    pub fn open() -> Result<Self> {
        let service = std::env::var(SERVICE_VARIABLE)
            .ok()
            .filter(|name| !name.is_empty())
            .unwrap_or_else(|| SERVICE.to_owned());
        Ok(Self {
            store: platform_store().map_err(|error| explain(&error))?,
            service,
            locks: state_directory()?,
        })
    }

    fn entry(&self, user: &str) -> Result<Entry> {
        Entry::new_in_store(&self.store, &self.service, user).map_err(|error| explain(&error))
    }

    fn read(&self, user: &str) -> Result<Option<String>> {
        let entry = self.entry(user)?;
        match surely(|| entry.get_secret()) {
            Ok(secret) => String::from_utf8(secret).map(Some).map_err(|_| damaged()),
            Err(KeyringError::NoEntry) => Ok(None),
            Err(error) => Err(explain(&error)),
        }
    }

    fn write(&self, user: &str, content: &str) -> Result<()> {
        let entry = self.entry(user)?;
        let kept = lasting(
            || entry.set_secret(content.as_bytes()),
            || matches!(entry.get_secret(), Ok(found) if found == content.as_bytes()),
        );
        match kept.map_err(|error| explain(&error))? {
            true => Ok(()),
            false => Err(lost(
                "the system keyring did not keep the sign-in; try again",
            )),
        }
    }

    fn erase(&self, user: &str) -> Result<bool> {
        let entry = self.entry(user)?;
        match surely(|| entry.delete_credential()) {
            Ok(()) => {}
            Err(KeyringError::NoEntry) => return Ok(false),
            Err(error) => return Err(explain(&error)),
        }
        let is_gone = || matches!(entry.get_secret(), Err(KeyringError::NoEntry));
        let again = || match entry.delete_credential() {
            Err(KeyringError::NoEntry) => Ok(()),
            answer => answer,
        };
        match is_gone() || lasting(again, is_gone).map_err(|error| explain(&error))? {
            true => Ok(true),
            false => Err(lost(
                "the system keyring still has the sign-in; sign out again",
            )),
        }
    }

    fn erase_parts(&self, server: &str, first: &str) -> Result<()> {
        let Some(first) = First::read(first) else {
            return Ok(());
        };
        for number in 1..first.parts {
            self.erase(&part_name(server, first.set, number))?;
        }
        Ok(())
    }

    /// The whole text, or nothing when a part is missing.
    fn assemble(&self, server: &str, first: &str) -> Result<Option<String>> {
        let first = First::read(first).ok_or_else(damaged)?;
        let mut whole = first.text.to_owned();
        for number in 1..first.parts {
            match self.read(&part_name(server, first.set, number))? {
                Some(part) => whole += &part,
                None => return Ok(None),
            }
        }
        Ok(Some(whole))
    }
}

/// Asks again before it believes that an entry is missing. While other programs change
/// theirs, Windows can deny for a moment that an entry exists. A person would be told to
/// sign in again, or that there is nothing to sign out of.
fn surely<T>(ask: impl Fn() -> keyring_core::Result<T>) -> keyring_core::Result<T> {
    for _ in 0..2 {
        match ask() {
            Err(KeyringError::NoEntry) => std::thread::sleep(Duration::from_millis(100)),
            answer => return answer,
        }
    }
    ask()
}

/// Makes a change until it can be seen, and tells whether it can. While other programs
/// change theirs, Windows can confirm a change that it then does not have. A person would
/// be told that they are signed out while their sign-in is still there.
fn lasting(
    change: impl Fn() -> keyring_core::Result<()>,
    is_seen: impl Fn() -> bool,
) -> keyring_core::Result<bool> {
    for _ in 0..5 {
        change()?;
        if is_seen() {
            return Ok(true);
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    Ok(false)
}

/// `parts:set:text`, the content of a server's own entry.
struct First<'a> {
    parts: usize,
    set: &'a str,
    text: &'a str,
}

impl<'a> First<'a> {
    fn read(content: &'a str) -> Option<Self> {
        let mut fields = content.splitn(3, ':');
        let parts = fields.next()?.parse().ok()?;
        let (set, text) = (fields.next()?, fields.next()?);
        (1..=MOST_PARTS)
            .contains(&parts)
            .then_some(Self { parts, set, text })
    }
}

fn part_name(server: &str, set: &str, number: usize) -> String {
    format!("{server}#{set}#{number}")
}

impl TokenStore for KeyringStore {
    fn load(&self, server: &str) -> Result<Option<Session>> {
        // Another client may replace the parts while they are read.
        for _ in 0..5 {
            let Some(first) = self.read(server)? else {
                return Ok(None);
            };
            if let Some(whole) = self.assemble(server, &first)? {
                return serde_json::from_str(&whole).map_err(|_| damaged());
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        Err(damaged())
    }

    fn save(&self, server: &str, session: &Session) -> Result<()> {
        let whole = serde_json::to_string(session)
            .map_err(|_| Error::local("the sign-in cannot be stored"))?;
        let parts = split(&whole);
        if parts.len() > MOST_PARTS {
            return Err(Error::local("the sign-in is too large for the keyring"));
        }
        let old = self.read(server).unwrap_or_default();
        let set = uuid::Uuid::new_v4().simple().to_string();
        for (number, part) in parts.iter().enumerate().skip(1) {
            self.write(&part_name(server, &set, number), part)?;
        }
        self.write(server, &format!("{}:{set}:{}", parts.len(), parts[0]))?;
        // The new sign-in is complete, so old parts that cannot be erased are no failure.
        if let Some(old) = old {
            let _ = self.erase_parts(server, &old);
        }
        Ok(())
    }

    fn delete(&self, server: &str) -> Result<bool> {
        let first = self.read(server).unwrap_or_default();
        let found = self.erase(server)?;
        if let Some(first) = first {
            self.erase_parts(server, &first)?;
        }
        Ok(found)
    }

    fn lock(&self, server: &str) -> Result<Guard<'_>> {
        let name: String = server
            .chars()
            .map(|c| if c.is_ascii_alphanumeric() { c } else { '-' })
            .collect();
        let failed =
            |error: std::io::Error| Error::local(format!("no lock file can be used: {error}"));
        std::fs::create_dir_all(&self.locks).map_err(failed)?;
        let file = File::options()
            .create(true)
            .truncate(false)
            .write(true)
            .open(self.locks.join(format!("{name}.lock")))
            .map_err(failed)?;
        file.lock().map_err(failed)?;
        Ok(Guard::Computer(file))
    }
}

/// Cuts at character boundaries into parts that fit, at least one.
fn split(text: &str) -> Vec<&str> {
    let mut parts = Vec::new();
    let mut rest = text;
    while rest.len() > PART {
        let (part, more) = rest.split_at(rest.floor_char_boundary(PART));
        parts.push(part);
        rest = more;
    }
    parts.push(rest);
    parts
}

fn damaged() -> Error {
    Error::new(
        Kind::NotSignedIn,
        "unreadable_sign_in",
        "the stored sign-in cannot be read; sign in again",
    )
}

fn lost(message: &str) -> Error {
    Error::new(Kind::Local, "keyring", message)
}

/// Describes a keyring failure without the stored bytes some of them carry.
fn explain(error: &KeyringError) -> Error {
    let why = match error {
        KeyringError::PlatformFailure(why) | KeyringError::NoStorageAccess(why) => {
            clean_line(&why.to_string())
        }
        KeyringError::Ambiguous(_) => "it holds several entries of the same name".into(),
        KeyringError::TooLong(..) => "an entry is too long".into(),
        _ => "it did not accept the entry".into(),
    };
    Error::new(
        Kind::Local,
        "keyring",
        format!("the system keyring cannot be used: {why}"),
    )
}

#[cfg(windows)]
fn platform_store() -> keyring_core::Result<Arc<CredentialStore>> {
    Ok(windows_native_keyring_store::Store::new()?)
}

#[cfg(target_os = "macos")]
fn platform_store() -> keyring_core::Result<Arc<CredentialStore>> {
    Ok(apple_native_keyring_store::keychain::Store::new()?)
}

#[cfg(all(unix, not(target_os = "macos")))]
fn platform_store() -> keyring_core::Result<Arc<CredentialStore>> {
    Ok(zbus_secret_service_keyring_store::Store::new()?)
}

/// Where this program keeps files that are not secret.
pub fn state_directory() -> Result<PathBuf> {
    let from = |variable: &str| {
        std::env::var_os(variable)
            .map(PathBuf::from)
            .filter(|path| path.is_absolute())
    };
    let base = if cfg!(windows) {
        from("LOCALAPPDATA")
    } else if cfg!(target_os = "macos") {
        from("HOME").map(|home| home.join("Library/Application Support"))
    } else {
        from("XDG_STATE_HOME").or_else(|| from("HOME").map(|home| home.join(".local/state")))
    };
    base.map(|base| base.join("turul"))
        .ok_or_else(|| Error::local("this user has no directory for program state"))
}

#[cfg(test)]
mod tests {
    use std::any::Any;

    use keyring_core::Credential;
    use keyring_core::api::{CredentialApi, CredentialStoreApi};
    use turul_testkit::Scratch;

    use super::*;

    const SERVER: &str = "https://turul.example";

    fn session(token: &str) -> Session {
        Session {
            access_token: Secret::new(token),
            expires_at: Some("2030-01-01T00:00:00Z".parse().unwrap()),
            renewal: Some(Renewal {
                refresh_token: Secret::new("refresh"),
                token_url: "https://login.example/token".into(),
                client_id: "turul".into(),
                scope: "openid".into(),
                revocation_url: None,
            }),
        }
    }

    /// The real store logic over a keyring that lives in memory.
    fn mock(scratch: &Scratch) -> KeyringStore {
        let store: Arc<CredentialStore> = keyring_core::mock::Store::new().unwrap();
        KeyringStore {
            store,
            service: "turul-test".into(),
            locks: scratch.path().to_owned(),
        }
    }

    /// A keyring in memory that confirms some changes without making them.
    #[derive(Clone, Default)]
    struct Careless {
        kept: Arc<Mutex<HashMap<String, Vec<u8>>>>,
        /// How many of the next changes are lost.
        losing: Arc<Mutex<usize>>,
    }

    impl Careless {
        fn loses(&self) -> bool {
            let mut left = self.losing.lock().unwrap();
            let loses = *left > 0;
            *left = left.saturating_sub(1);
            loses
        }
    }

    struct Slot(Careless, String);

    impl CredentialApi for Slot {
        fn set_secret(&self, secret: &[u8]) -> keyring_core::Result<()> {
            if !self.0.loses() {
                let mut kept = self.0.kept.lock().unwrap();
                kept.insert(self.1.clone(), secret.to_vec());
            }
            Ok(())
        }

        fn get_secret(&self) -> keyring_core::Result<Vec<u8>> {
            let kept = self.0.kept.lock().unwrap();
            kept.get(&self.1).cloned().ok_or(KeyringError::NoEntry)
        }

        fn delete_credential(&self) -> keyring_core::Result<()> {
            self.get_secret()?;
            if !self.0.loses() {
                self.0.kept.lock().unwrap().remove(&self.1);
            }
            Ok(())
        }

        fn get_credential(&self) -> keyring_core::Result<Option<Arc<Credential>>> {
            self.get_secret().map(|_| None)
        }

        fn get_specifiers(&self) -> Option<(String, String)> {
            None
        }

        fn as_any(&self) -> &dyn Any {
            self
        }
    }

    impl CredentialStoreApi for Careless {
        fn vendor(&self) -> String {
            "careless".into()
        }

        fn id(&self) -> String {
            "careless".into()
        }

        fn build(
            &self,
            _: &str,
            user: &str,
            _: Option<&HashMap<&str, &str>>,
        ) -> keyring_core::Result<Entry> {
            let slot = Slot(self.clone(), user.to_owned());
            Ok(Entry::new_with_credential(Arc::new(slot)))
        }

        fn as_any(&self) -> &dyn Any {
            self
        }
    }

    fn careless(scratch: &Scratch) -> (Careless, KeyringStore) {
        let keyring = Careless::default();
        let store = KeyringStore {
            store: Arc::new(keyring.clone()),
            service: "turul-test".into(),
            locks: scratch.path().to_owned(),
        };
        (keyring, store)
    }

    /// Every operation, on whichever keyring is behind `store`.
    fn exercise(store: &KeyringStore) {
        assert_eq!(store.load(SERVER).unwrap(), None);
        assert!(!store.delete(SERVER).unwrap());
        for length in [10, PART * 3, 100, PART * 2 + 17] {
            let session = session(&"é".repeat(length));
            store.save(SERVER, &session).unwrap();
            assert_eq!(store.load(SERVER).unwrap(), Some(session));
        }
        assert_eq!(store.load("https://other.example").unwrap(), None);
        let first = store.read(SERVER).unwrap().unwrap();
        let first = First::read(&first).unwrap();
        let part = part_name(SERVER, first.set, 1);
        assert!(store.read(&part).unwrap().is_some());
        assert!(store.delete(SERVER).unwrap());
        assert_eq!(store.load(SERVER).unwrap(), None);
        assert_eq!(store.read(&part).unwrap(), None);
    }

    #[test]
    fn long_sign_ins_are_stored_in_parts_and_leave_nothing_behind() {
        exercise(&mock(&Scratch::new("keyring")));
    }

    #[test]
    #[cfg_attr(
        not(windows),
        ignore = "needs a running Secret Service or an unlocked keychain"
    )]
    fn the_keyring_of_this_computer_holds_long_sign_ins() {
        let scratch = Scratch::new("keyring");
        exercise(&KeyringStore {
            store: platform_store().unwrap(),
            service: format!("turul-test-{}", uuid::Uuid::new_v4()),
            locks: scratch.path().to_owned(),
        });
    }

    #[test]
    fn a_damaged_entry_asks_for_a_new_sign_in_and_can_be_replaced() {
        let store = mock(&Scratch::new("keyring"));
        for damage in ["", "nonsense", "99999:a:b", "2:gone:{", "1:a:{}"] {
            store.write(SERVER, damage).unwrap();
            let error = store.load(SERVER).unwrap_err();
            assert_eq!(error.kind, Kind::NotSignedIn, "{damage}");
        }
        store.save(SERVER, &session("new")).unwrap();
        assert_eq!(store.load(SERVER).unwrap(), Some(session("new")));
    }

    #[test]
    fn an_entry_that_is_denied_for_a_moment_is_still_found() {
        let store = mock(&Scratch::new("keyring"));
        let deny = || {
            let entry = store.entry(SERVER).unwrap();
            let entry = entry.as_any().downcast_ref::<keyring_core::mock::Cred>();
            entry.unwrap().set_error(KeyringError::NoEntry);
        };
        store.save(SERVER, &session("kept")).unwrap();
        deny();
        assert_eq!(store.load(SERVER).unwrap(), Some(session("kept")));
        deny();
        assert!(store.erase(SERVER).unwrap());
        assert_eq!(store.load(SERVER).unwrap(), None);
    }

    #[test]
    fn a_change_that_was_only_confirmed_is_made_again() {
        let (keyring, store) = careless(&Scratch::new("keyring"));
        for token in ["short", &"long".repeat(PART)] {
            *keyring.losing.lock().unwrap() = 3;
            store.save(SERVER, &session(token)).unwrap();
            assert_eq!(store.load(SERVER).unwrap(), Some(session(token)));
        }
        *keyring.losing.lock().unwrap() = 3;
        assert!(store.delete(SERVER).unwrap());
        assert!(keyring.kept.lock().unwrap().is_empty());
    }

    #[test]
    fn nobody_is_told_that_a_lost_change_was_made() {
        let (keyring, store) = careless(&Scratch::new("keyring"));
        store.save(SERVER, &session("old")).unwrap();
        *keyring.losing.lock().unwrap() = usize::MAX;
        let error = store.delete(SERVER).unwrap_err();
        assert_eq!((error.kind, &*error.code), (Kind::Local, "keyring"));
        let error = store.save(SERVER, &session("new")).unwrap_err();
        assert_eq!((error.kind, &*error.code), (Kind::Local, "keyring"));
        assert_eq!(store.load(SERVER).unwrap(), Some(session("old")));
    }

    #[test]
    fn only_one_client_changes_a_sign_in_at_a_time() {
        let scratch = Scratch::new("keyring");
        let (one, two) = (mock(&scratch), mock(&scratch));
        let guard = one.lock(SERVER).unwrap();
        let waiting = std::thread::spawn(move || two.lock(SERVER).map(drop));
        std::thread::sleep(Duration::from_millis(200));
        assert!(!waiting.is_finished());
        drop(guard);
        waiting.join().unwrap().unwrap();
    }

    #[test]
    fn a_session_never_prints_its_tokens() {
        let shown = format!("{:?}", session("hunter2"));
        assert!(!shown.contains("hunter2") && !shown.contains("\"refresh\""));
    }
}
