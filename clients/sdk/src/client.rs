//! The operations a person can ask a Turul server for.

use std::marker::PhantomData;
use std::sync::Arc;
use std::time::{Duration, Instant};

use serde::Serialize;
use serde::de::DeserializeOwned;
use url::form_urlencoded;
use uuid::Uuid;

use crate::accounts::{LinkGroup, Linked};
use crate::error::{Error, Kind, Result};
use crate::http::{self, Call, SignInHttp, TurulHttp};
use crate::models::{
    Account, AgentEvidence, ContextReport, Diff, GraphView, Health, Me, ProfileSummary, Review,
    ReviewPage, SignIn, UsageReport,
};
use crate::requests::{Credential, NewReview, check_name, is_submission_key};
use crate::server::Server;
use crate::sign_in::{self, Prompt, Stop};
use crate::text::{Secret, clean_line};
use crate::tokens::{Session, TokenStore};

/// Renew this long before the access token ends, so that it survives the request.
const MARGIN: Duration = Duration::from_secs(30);
/// How long `wait` tolerates a server that does not answer.
const PATIENCE: Duration = Duration::from_secs(120);
/// How many of the newest reviews are searched for a shortened ID.
const SEARCHED: usize = 1000;

/// One operation of the contract. The tests compare all of them with it.
pub(crate) struct Operation<T> {
    pub method: &'static str,
    pub path: &'static str,
    pub query: &'static [&'static str],
    pub success: u16,
    pub public: bool,
    pub body: bool,
    answer: PhantomData<fn() -> T>,
}

macro_rules! operations {
    ($($name:ident: $answer:ty = $method:literal $path:literal
        [$($query:literal),*] $success:literal $($flag:ident)*;)+) => {
        $(pub(crate) const $name: Operation<$answer> = operations!(@flags [$($flag)*] Operation {
            method: $method,
            path: $path,
            query: &[$($query),*],
            success: $success,
            public: false,
            body: false,
            answer: PhantomData,
        });)+

        /// Method, path, query, status, public, body and answer type of every operation.
        #[cfg(test)]
        #[allow(clippy::type_complexity)]
        pub(crate) fn all() -> Vec<(
            &'static str, &'static str, &'static [&'static str], u16, bool, bool, &'static str,
        )> {
            vec![$((
                $name.method, $name.path, $name.query, $name.success, $name.public, $name.body,
                std::any::type_name::<$answer>(),
            )),+]
        }
    };
    (@flags [] $operation:expr) => { $operation };
    (@flags [$flag:ident] $operation:expr) => {{
        let mut operation = $operation;
        operation.$flag = true;
        operation
    }};
}

operations! {
    HEALTH: Health = "GET" "/health" [] 200 public;
    READY: Health = "GET" "/ready" [] 200 public;
    SIGN_IN: SignIn = "GET" "/v1/auth" [] 200 public;
    ME: Me = "GET" "/v1/me" [] 200;
    PROFILES: Vec<ProfileSummary> = "GET" "/v1/profiles" [] 200;
    ACCOUNTS: Vec<Account> = "GET" "/v1/accounts" [] 200;
    LINK: () = "PUT" "/v1/accounts/{name}" [] 204 body;
    UNLINK: () = "DELETE" "/v1/accounts/{name}" [] 204;
    CHECK: () = "POST" "/v1/accounts/{name}/check" [] 204;
    SUBMIT: Review = "POST" "/v1/reviews" [] 202 body;
    REVIEWS: ReviewPage = "GET" "/v1/reviews" ["before", "limit"] 200;
    REVIEW: Review = "GET" "/v1/reviews/{review}" [] 200;
    CANCEL: () = "POST" "/v1/reviews/{review}/cancel" [] 204;
    CONTEXT: ContextReport = "GET" "/v1/reviews/{review}/context" [] 200;
    DIFF: Diff = "GET" "/v1/reviews/{review}/diff" ["path", "source"] 200;
    GRAPH: GraphView = "GET" "/v1/reviews/{review}/graph" ["depth", "focus"] 200;
    EVIDENCE: AgentEvidence = "GET" "/v1/reviews/{review}/evidence" [] 200;
    USAGE: UsageReport = "GET" "/v1/usage" ["limit", "review"] 200;
}

/// What one request adds to its operation.
#[derive(Default)]
struct Details<'a> {
    /// Replaces the placeholder in the path.
    subject: Option<&'a str>,
    query: &'a [(&'static str, Option<String>)],
    body: Option<Vec<u8>>,
    submission_key: Option<&'a str>,
}

fn json(value: &impl Serialize) -> Result<Vec<u8>> {
    serde_json::to_vec(value).map_err(|_| Error::invalid("the request cannot be written as JSON"))
}

/// Which review a person means.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ReviewName {
    Latest,
    Id(Uuid),
    /// The first characters of an ID, in lower case.
    Prefix(String),
}

impl ReviewName {
    pub fn parse(text: &str) -> Result<Self> {
        if text == "latest" {
            return Ok(Self::Latest);
        }
        if let Ok(id) = Uuid::try_parse(text) {
            return Ok(Self::Id(id));
        }
        let prefix = text.to_ascii_lowercase();
        let plausible = (4..36).contains(&prefix.len())
            && prefix.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-');
        if plausible {
            return Ok(Self::Prefix(prefix));
        }
        Err(Error::invalid(format!(
            "\"{}\" is not a review ID; use the ID, its first characters or \"latest\"",
            clean_line(text)
        )))
    }
}

/// A person's connection to one Turul server. Copies share the sign-in.
#[derive(Clone)]
pub struct Client(Arc<Inner>);

struct Inner {
    server: Server,
    http: TurulHttp,
    sign_in: SignInHttp,
    store: Arc<dyn TokenStore>,
}

impl Client {
    pub fn new(server: Server, store: Arc<dyn TokenStore>) -> Self {
        Self(Arc::new(Inner {
            http: TurulHttp::new(&server),
            sign_in: SignInHttp::new(&server),
            server,
            store,
        }))
    }

    pub fn server(&self) -> &Server {
        &self.0.server
    }

    fn origin(&self) -> &str {
        self.0.server.origin()
    }

    // --- the sign-in ------------------------------------------------------------------

    /// How the server wants people to sign in.
    pub fn sign_in_method(&self) -> Result<SignIn> {
        self.call(&SIGN_IN, Details::default())
    }

    /// Whether a sign-in is stored. It may have ended in the meantime.
    pub fn has_sign_in(&self) -> Result<bool> {
        Ok(self.0.store.load(self.origin())?.is_some())
    }

    /// Signs in with a device code and stores the result once the server accepts it.
    pub fn sign_in(&self, show: &mut dyn FnMut(&Prompt), stop: &Stop) -> Result<Me> {
        let about = self.sign_in_method()?;
        let session = sign_in::sign_in(&self.0.sign_in, &about, show, stop)?;
        self.accept(session)
    }

    /// Signs in with a token that an administrator handed out.
    pub fn sign_in_with_token(&self, token: Secret) -> Result<Me> {
        if !sign_in::is_token(&token) {
            return Err(Error::invalid("that is not a token"));
        }
        self.accept(Session {
            access_token: token,
            expires_at: None,
            renewal: None,
        })
    }

    fn accept(&self, session: Session) -> Result<Me> {
        let answer = self.send(&ME, &Details::default(), Some(&session.access_token))?;
        let me = http::read(&answer, ME.success)?;
        let _guard = self.0.store.lock(self.origin())?;
        self.0.store.save(self.origin(), &session)?;
        Ok(me)
    }

    /// Forgets the sign-in here and asks the identity provider to end it. Tells whether
    /// there was one.
    pub fn sign_out(&self) -> Result<bool> {
        let guard = self.0.store.lock(self.origin())?;
        let session = self.0.store.load(self.origin());
        let found = self.0.store.delete(self.origin())?;
        drop(guard);
        if let Ok(Some(renewal)) = session.map(|session| session?.renewal) {
            sign_in::revoke(&self.0.sign_in, &renewal);
        }
        Ok(found)
    }

    /// Waits until no client is renewing the sign-in.
    pub fn settle(&self) {
        drop(self.0.store.lock(self.origin()));
    }

    fn not_signed_in(&self) -> Error {
        Error::not_signed_in(format!("you are not signed in to {}", self.origin()))
    }

    /// The stored access token, renewed when it is about to end. The keyring is read
    /// every time, so that signing out in another client counts at once.
    fn token(&self) -> Result<Secret> {
        let session = self.0.store.load(self.origin())?;
        let session = session.ok_or_else(|| self.not_signed_in())?;
        if session.lasts(MARGIN) {
            return Ok(session.access_token);
        }
        self.renew(&session.access_token)
    }

    /// Replaces the access token `old`, unless another client already did.
    fn renew(&self, old: &Secret) -> Result<Secret> {
        let store = &self.0.store;
        let _guard = store.lock(self.origin())?;
        let session = store.load(self.origin())?;
        let session = session.ok_or_else(|| self.not_signed_in())?;
        if session.access_token != *old && session.lasts(MARGIN) {
            return Ok(session.access_token);
        }
        let renewal = session
            .renewal
            .ok_or_else(|| Error::not_signed_in("the sign-in has ended; sign in again"))?;
        let error = match sign_in::renew(&self.0.sign_in, &renewal) {
            Ok(session) => {
                // Stored before it is used: the old refresh token is spent by now.
                store.save(self.origin(), &session)?;
                return Ok(session.access_token);
            }
            Err(error) if error.kind != Kind::NotSignedIn => return Err(error),
            Err(error) => error,
        };
        // A client that does not share the lock may have spent the refresh token first.
        // Then its new sign-in is the one that counts.
        match store.load(self.origin())? {
            Some(other) if other.renewal.as_ref() != Some(&renewal) => Ok(other.access_token),
            _ => {
                store.delete(self.origin())?;
                Err(error)
            }
        }
    }

    // --- requests ---------------------------------------------------------------------

    fn send<T>(
        &self,
        operation: &Operation<T>,
        details: &Details<'_>,
        token: Option<&Secret>,
    ) -> Result<http::Answer> {
        debug_assert_eq!(operation.body, details.body.is_some());
        debug_assert!(
            details
                .query
                .iter()
                .all(|(name, _)| operation.query.contains(name))
        );
        let mut target = match (details.subject, operation.path.split_once('{')) {
            (Some(subject), Some((start, end))) => {
                let end = end.split_once('}').map_or("", |(_, end)| end);
                format!("{start}{subject}{end}")
            }
            _ => operation.path.to_owned(),
        };
        let mut query = form_urlencoded::Serializer::new(String::new());
        for (name, value) in details.query {
            if let Some(value) = value {
                query.append_pair(name, value);
            }
        }
        let query = query.finish();
        if !query.is_empty() {
            target = format!("{target}?{query}");
        }
        self.0.http.send(&Call {
            method: operation.method,
            target: &target,
            token,
            body: details.body.as_deref(),
            submission_key: details.submission_key,
        })
    }

    fn call<T: DeserializeOwned>(
        &self,
        operation: &Operation<T>,
        details: Details<'_>,
    ) -> Result<T> {
        if operation.public {
            return http::read(&self.send(operation, &details, None)?, operation.success);
        }
        let token = self.token()?;
        let mut answer = self.send(operation, &details, Some(&token))?;
        if answer.status == 401 {
            let token = self.renew(&token)?;
            answer = self.send(operation, &details, Some(&token))?;
        }
        http::read(&answer, operation.success)
    }

    fn get<T: DeserializeOwned>(&self, operation: &Operation<T>) -> Result<T> {
        self.call(operation, Details::default())
    }

    fn about<T: DeserializeOwned>(&self, operation: &Operation<T>, review: Uuid) -> Result<T> {
        self.call(
            operation,
            Details {
                subject: Some(&review.to_string()),
                ..Details::default()
            },
        )
    }

    // --- the server and the person ----------------------------------------------------

    pub fn health(&self) -> Result<Health> {
        self.get(&HEALTH)
    }

    /// Which parts of the server work. An answer that says "not ready" is no failure.
    pub fn ready(&self) -> Result<Health> {
        let answer = self.send(&READY, &Details::default(), None)?;
        let expected = if answer.status == 503 { 503 } else { 200 };
        http::read(&answer, expected).or_else(|_| http::read(&answer, 200))
    }

    pub fn me(&self) -> Result<Me> {
        self.get(&ME)
    }

    pub fn profiles(&self) -> Result<Vec<ProfileSummary>> {
        self.get(&PROFILES)
    }

    // --- accounts ---------------------------------------------------------------------

    pub fn accounts(&self) -> Result<Vec<Account>> {
        self.get(&ACCOUNTS)
    }

    pub fn link(&self, account: &str, credential: &Credential) -> Result<()> {
        check_name("account", account)?;
        credential.check()?;
        self.call(
            &LINK,
            Details {
                subject: Some(account),
                body: Some(json(credential)?),
                ..Details::default()
            },
        )
    }

    /// Links every account of a group with one sign-in. Accounts are independent, so
    /// one that fails does not keep the others from being linked.
    pub fn link_group(
        &self,
        group: &LinkGroup,
        show: &mut dyn FnMut(&Prompt),
        stop: &Stop,
    ) -> Result<Vec<Linked>> {
        let tokens = sign_in::device_sign_in(&self.0.sign_in, &group.sign_in, show, stop)?;
        let credential = Credential::Bearer {
            token: tokens.access_token,
            refresh_token: tokens.refresh_token,
            expires_at: tokens.expires_at,
        };
        let linked = group.accounts.iter().map(|account| Linked {
            account: account.clone(),
            outcome: self.link(account.raw(), &credential),
        });
        Ok(linked.collect())
    }

    pub fn unlink(&self, account: &str) -> Result<()> {
        self.with_account(&UNLINK, account)
    }

    /// Asks the provider whether the linked credential still works.
    pub fn check(&self, account: &str) -> Result<()> {
        self.with_account(&CHECK, account)
    }

    fn with_account(&self, operation: &Operation<()>, account: &str) -> Result<()> {
        check_name("account", account)?;
        self.call(
            operation,
            Details {
                subject: Some(account),
                ..Details::default()
            },
        )
    }

    // --- reviews ----------------------------------------------------------------------

    /// Starts a review. With the same key, repeating it does not start a second one.
    pub fn submit(&self, review: &NewReview, key: Option<&str>) -> Result<Review> {
        review.check()?;
        let fresh = Uuid::new_v4().to_string();
        let key = key.unwrap_or(&fresh);
        if !is_submission_key(key) {
            return Err(Error::invalid(
                "a submission key has 8 to 100 letters, digits, dashes or underscores",
            ));
        }
        self.call(
            &SUBMIT,
            Details {
                body: Some(json(review)?),
                submission_key: Some(key),
                ..Details::default()
            },
        )
    }

    /// The newest reviews, or those before the cursor of an earlier page.
    pub fn reviews(&self, limit: usize, before: Option<&str>) -> Result<ReviewPage> {
        self.call(
            &REVIEWS,
            Details {
                query: &[
                    ("limit", Some(limit.clamp(1, 100).to_string())),
                    ("before", before.map(str::to_owned)),
                ],
                ..Details::default()
            },
        )
    }

    /// Finds the full ID of a review.
    pub fn find(&self, name: &ReviewName) -> Result<Uuid> {
        let prefix = match name {
            ReviewName::Id(id) => return Ok(*id),
            ReviewName::Latest => {
                let newest = self.reviews(1, None)?.reviews.into_iter().next();
                return newest
                    .map(|review| review.id)
                    .ok_or_else(|| Error::new(Kind::NotFound, "not_found", "there is no review"));
            }
            ReviewName::Prefix(prefix) => prefix,
        };
        let mut found = None;
        let (mut searched, mut before) = (0, None);
        while searched < SEARCHED {
            let page = self.reviews(100, before.as_deref())?;
            searched += page.reviews.len();
            for review in &page.reviews {
                if review.id.to_string().starts_with(prefix) && found.replace(review.id).is_some() {
                    return Err(Error::invalid(format!(
                        "several reviews start with {prefix}; use more of the ID"
                    )));
                }
            }
            match page.next {
                Some(next) if !page.reviews.is_empty() => before = Some(next.raw().to_owned()),
                _ => break,
            }
        }
        found.ok_or_else(|| {
            Error::new(
                Kind::NotFound,
                "not_found",
                format!("no review you may see starts with {prefix}"),
            )
        })
    }

    pub fn review(&self, review: Uuid) -> Result<Review> {
        self.about(&REVIEW, review)
    }

    pub fn cancel(&self, review: Uuid) -> Result<()> {
        self.about(&CANCEL, review)
    }

    /// Follows a review until nothing more happens to it. `seen` gets every answer.
    /// Short outages are tolerated.
    pub fn wait(
        &self,
        review: Uuid,
        limit: Option<Duration>,
        stop: &Stop,
        seen: &mut dyn FnMut(&Review),
    ) -> Result<Review> {
        let start = Instant::now();
        let mut heard = start;
        loop {
            match self.review(review) {
                Ok(review) => {
                    heard = Instant::now();
                    seen(&review);
                    if review.state.is_final() {
                        return Ok(review);
                    }
                }
                Err(error) if error.kind == Kind::Unavailable && heard.elapsed() < PATIENCE => {}
                Err(error) => return Err(error),
            }
            if limit.is_some_and(|limit| start.elapsed() >= limit) {
                return Err(Error::new(
                    Kind::Unavailable,
                    "still_running",
                    format!("review {review} is still running; waiting for it ended"),
                ));
            }
            // Quick reviews are shown quickly, long ones are not asked about needlessly.
            let pause = (start.elapsed() / 10).clamp(POLL_FAST, POLL_SLOW);
            stop.sleep(limit.map_or(pause, |limit| pause.min(limit)))?;
        }
    }

    pub fn context(&self, review: Uuid) -> Result<ContextReport> {
        self.about(&CONTEXT, review)
    }

    /// One file of the comparison. Without a source, the primary one is shown. Without a
    /// path, the server picks a file.
    pub fn diff(&self, review: Uuid, source: Option<&str>, path: Option<&str>) -> Result<Diff> {
        self.call(
            &DIFF,
            Details {
                subject: Some(&review.to_string()),
                query: &[
                    ("source", source.map(str::to_owned)),
                    ("path", path.map(str::to_owned)),
                ],
                ..Details::default()
            },
        )
    }

    /// What the change is related to, or what surrounds one entity.
    pub fn graph(&self, review: Uuid, focus: Option<&str>, depth: Option<u8>) -> Result<GraphView> {
        self.call(
            &GRAPH,
            Details {
                subject: Some(&review.to_string()),
                query: &[
                    ("focus", focus.map(str::to_owned)),
                    ("depth", depth.map(|depth| depth.to_string())),
                ],
                ..Details::default()
            },
        )
    }

    /// The only part of a review that coding agents may see.
    pub fn evidence(&self, review: Uuid) -> Result<AgentEvidence> {
        self.about(&EVIDENCE, review)
    }

    pub fn usage(&self, review: Option<Uuid>, limit: usize) -> Result<UsageReport> {
        self.call(
            &USAGE,
            Details {
                query: &[
                    ("review", review.map(|review| review.to_string())),
                    ("limit", Some(limit.clamp(1, 100).to_string())),
                ],
                ..Details::default()
            },
        )
    }
}

const POLL_FAST: Duration = Duration::from_millis(500);
const POLL_SLOW: Duration = Duration::from_secs(3);

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_review_is_named_by_id_prefix_or_latest() {
        let id = "6f1c0d52-6a39-4a4e-9d5f-0b8f6f9c2a10";
        assert_eq!(
            ReviewName::parse(id).unwrap(),
            ReviewName::Id(id.parse().unwrap())
        );
        assert_eq!(ReviewName::parse("latest").unwrap(), ReviewName::Latest);
        assert_eq!(
            ReviewName::parse("6F1C").unwrap(),
            ReviewName::Prefix("6f1c".into())
        );
        for wrong in ["", "abc", "last", "../me", "6f1c?x", "102\u{1b}[2J"] {
            let error = ReviewName::parse(wrong).unwrap_err();
            assert!(!error.message.contains('\u{1b}'));
        }
    }
}
