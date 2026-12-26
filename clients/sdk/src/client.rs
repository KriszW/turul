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
    Account, AgentEvidence, ContextReport, Diff, Found, GraphView, Handed, Health, Me, NameReport,
    ProfileSummary, Question, QuestionPage, QuestionSummary, Review, ReviewPage, ReviewState,
    SentReport, ShownReport, SignIn, SourceReport, UsageReport,
};
use crate::requests::{
    AgentSession, Credential, NewAgentLookup, NewContextRequest, NewLookup, NewLookupRequest,
    NewPendingFile, NewQuestion, NewReview, check_name, check_pending, is_evidence,
    is_submission_key,
};
use crate::server::Server;
use crate::sign_in::{self, Prompt, Stop};
use crate::text::{Secret, Text, clean_line};
use crate::tokens::{Session, TokenStore};

/// Renew this long before the access token ends, so that it survives the request.
const MARGIN: Duration = Duration::from_secs(30);
/// How long `wait` tolerates a server that does not answer.
const PATIENCE: Duration = Duration::from_secs(120);
/// How many of the newest reviews or questions are searched for a shortened ID.
const SEARCHED: usize = 1000;
/// How long a lookup is asked for again while the server still reads what it needs.
const READING: Duration = Duration::from_secs(300);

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
    SOURCES: SourceReport = "GET" "/v1/profiles/{name}/sources" [] 200;
    LOOK: Found = "POST" "/v1/lookups" [] 200 body;
    ASK: Question = "POST" "/v1/questions" [] 202 body;
    QUESTIONS: QuestionPage = "GET" "/v1/questions" ["before", "conversation", "limit"] 200;
    QUESTION: Question = "GET" "/v1/questions/{question}" [] 200;
    CANCEL_QUESTION: () = "POST" "/v1/questions/{question}/cancel" [] 204;
    OPEN_EVIDENCE: Found = "GET" "/v1/questions/{question}/evidence/{evidence}" [] 200;
    NAMES: NameReport = "GET" "/v1/questions/{question}/names" [] 200;
    SHOWN: ShownReport = "GET" "/v1/questions/{question}/shown" [] 200;
    SENT: SentReport = "GET" "/v1/questions/{question}/sent/{step}" [] 200;
    AGENT_CONTEXT: Handed = "POST" "/v1/agents/context" [] 200 body;
    AGENT_LOOK: Handed = "POST" "/v1/agents/lookups" [] 200 body;
    AGENT_SOURCES: SourceReport = "GET" "/v1/agents/sources" ["profile", "session"] 200;
}

/// What one request adds to its operation.
#[derive(Default)]
struct Details<'a> {
    /// Replace the placeholders in the path, in their order.
    subjects: &'a [&'a str],
    query: &'a [(&'static str, Option<String>)],
    body: Option<Vec<u8>>,
    submission_key: Option<&'a str>,
}

fn json(value: &impl Serialize) -> Result<Vec<u8>> {
    serde_json::to_vec(value).map_err(|_| Error::invalid("the request cannot be written as JSON"))
}

/// `path` with each placeholder replaced by the next of `subjects`.
fn filled(path: &str, subjects: &[&str]) -> String {
    debug_assert_eq!(path.matches('{').count(), subjects.len());
    let mut target = String::new();
    let mut rest = path;
    for subject in subjects {
        let (start, end) = rest.split_once('{').unwrap_or((rest, ""));
        target = target + start + subject;
        rest = end.split_once('}').map_or("", |(_, end)| end);
    }
    target + rest
}

/// Repeats a lookup while the server says that it is still reading or busy.
fn patiently<T>(stop: &Stop, look: impl Fn() -> Result<T>) -> Result<T> {
    let start = Instant::now();
    loop {
        match look() {
            Err(error)
                if ["still_reading", "too_many_lookups", "busy"].contains(&&*error.code)
                    && start.elapsed() < READING =>
            {
                stop.sleep(POLL_FAST)?;
            }
            other => return other,
        }
    }
}

/// Which review or question a person means.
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
            "\"{}\" is not an ID; use the ID, its first characters or \"latest\"",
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
        let mut target = filled(operation.path, details.subjects);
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

    fn about<T: DeserializeOwned>(&self, operation: &Operation<T>, job: Uuid) -> Result<T> {
        self.call(
            operation,
            Details {
                subjects: &[&job.to_string()],
                ..Details::default()
            },
        )
    }

    /// Starts something. With the same key, repeating it does not start it twice.
    fn start<T: DeserializeOwned>(
        &self,
        operation: &Operation<T>,
        request: &impl Serialize,
        key: Option<&str>,
    ) -> Result<T> {
        let fresh = Uuid::new_v4().to_string();
        let key = key.unwrap_or(&fresh);
        if !is_submission_key(key) {
            return Err(Error::invalid(
                "a submission key has 8 to 100 letters, digits, dashes or underscores",
            ));
        }
        self.call(
            operation,
            Details {
                body: Some(json(request)?),
                submission_key: Some(key),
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
                subjects: &[account],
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
        let tokens = sign_in::account_sign_in(&self.0.sign_in, &group.sign_in, show, stop)?;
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
                subjects: &[account],
                ..Details::default()
            },
        )
    }

    // --- reviews ----------------------------------------------------------------------

    /// Starts a review. With the same key, repeating it does not start a second one.
    pub fn submit(&self, review: &NewReview, key: Option<&str>) -> Result<Review> {
        review.check()?;
        self.start(&SUBMIT, review, key)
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
        find("review", name, |limit, before| {
            let page = self.reviews(limit, before)?;
            let ids = page.reviews.iter().map(|review| review.id).collect();
            Ok((ids, page.next))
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
        let what = format!("review {review}");
        let look = || {
            let review = self.review(review)?;
            seen(&review);
            Ok((review.state, review))
        };
        follow(&what, limit, stop, look)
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
                subjects: &[&review.to_string()],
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
                subjects: &[&review.to_string()],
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

/// Questions, and looking things up without a model.
impl Client {
    /// What a profile can look things up in.
    pub fn sources(&self, profile: &str, stop: &Stop) -> Result<SourceReport> {
        check_name("profile", profile)?;
        patiently(stop, || {
            self.call(
                &SOURCES,
                Details {
                    subjects: &[profile],
                    ..Details::default()
                },
            )
        })
    }

    /// Looks one thing up as the person, without a model. The first lookup of a profile
    /// can take minutes, because the server reads the repositories then.
    pub fn look(&self, profile: &str, lookup: &NewLookup, stop: &Stop) -> Result<Found> {
        self.compare(profile, lookup, &[], stop)
    }

    /// Looks up what a change breaks when files that nobody has committed belong to it. The
    /// server does not keep them.
    pub fn compare(
        &self,
        profile: &str,
        lookup: &NewLookup,
        pending: &[NewPendingFile],
        stop: &Stop,
    ) -> Result<Found> {
        check_name("profile", profile)?;
        lookup.check()?;
        check_pending(pending)?;
        let body = json(&NewLookupRequest {
            profile,
            lookup,
            pending,
        })?;
        patiently(stop, || {
            self.call(
                &LOOK,
                Details {
                    body: Some(body.clone()),
                    ..Details::default()
                },
            )
        })
    }

    /// Asks a question. With the same key, repeating it does not ask twice.
    pub fn ask(&self, question: &NewQuestion, key: Option<&str>) -> Result<Question> {
        question.check()?;
        self.start(&ASK, question, key)
    }

    /// The newest questions, or those before the cursor of an earlier page.
    pub fn questions(
        &self,
        limit: usize,
        before: Option<&str>,
        conversation: Option<Uuid>,
    ) -> Result<QuestionPage> {
        self.call(
            &QUESTIONS,
            Details {
                query: &[
                    ("limit", Some(limit.clamp(1, 100).to_string())),
                    ("before", before.map(str::to_owned)),
                    ("conversation", conversation.map(|id| id.to_string())),
                ],
                ..Details::default()
            },
        )
    }

    /// Every question of a conversation, the oldest first.
    pub fn conversation(&self, conversation: Uuid) -> Result<Vec<QuestionSummary>> {
        let mut questions = Vec::new();
        let mut before = None::<Text>;
        loop {
            let before_this = before.as_ref().map(Text::raw);
            let page = self.questions(100, before_this, Some(conversation))?;
            questions.extend(page.questions);
            before = page.next;
            if before.is_none() {
                questions.reverse();
                return Ok(questions);
            }
        }
    }

    /// Finds the full ID of a question.
    pub fn find_question(&self, name: &ReviewName) -> Result<Uuid> {
        find("question", name, |limit, before| {
            let page = self.questions(limit, before, None)?;
            let ids = page.questions.iter().map(|question| question.id).collect();
            Ok((ids, page.next))
        })
    }

    pub fn question(&self, question: Uuid) -> Result<Question> {
        self.about(&QUESTION, question)
    }

    pub fn cancel_question(&self, question: Uuid) -> Result<()> {
        self.about(&CANCEL_QUESTION, question)
    }

    /// Follows a question until it has an answer or failed. `seen` gets every state.
    pub fn wait_for_answer(
        &self,
        question: Uuid,
        limit: Option<Duration>,
        stop: &Stop,
        seen: &mut dyn FnMut(&Question),
    ) -> Result<Question> {
        let what = format!("question {question}");
        let look = || {
            let question = self.question(question)?;
            seen(&question);
            Ok((question.state, question))
        };
        follow(&what, limit, stop, look)
    }

    /// Reads something that an answer cites, as it is now and as the person may see it.
    pub fn open_evidence(&self, question: Uuid, evidence: &str, stop: &Stop) -> Result<Found> {
        if !is_evidence(evidence) {
            return Err(Error::invalid(format!(
                "\"{}\" is not evidence of an answer, such as e1",
                clean_line(evidence)
            )));
        }
        patiently(stop, || {
            self.call(
                &OPEN_EVIDENCE,
                Details {
                    subjects: &[&question.to_string(), evidence],
                    ..Details::default()
                },
            )
        })
    }

    /// What the tokens in an answer stand for, for the person who asked.
    pub fn names(&self, question: Uuid, stop: &Stop) -> Result<NameReport> {
        patiently(stop, || self.about(&NAMES, question))
    }

    /// Everything the model was told about what was found.
    pub fn shown(&self, question: Uuid) -> Result<ShownReport> {
        self.about(&SHOWN, question)
    }

    /// One request to the model, exactly as it was sent. The first step is 1.
    pub fn sent(&self, question: Uuid, step: u64) -> Result<SentReport> {
        self.call(
            &SENT,
            Details {
                subjects: &[&question.to_string(), &step.to_string()],
                ..Details::default()
            },
        )
    }
}

/// What coding agents read. All of it went through the tokenizer.
impl Client {
    /// What has to be known before a task is started: the key of a ticket, or what has to
    /// be done.
    pub fn task_context(&self, agent: &AgentSession, task: &str, stop: &Stop) -> Result<Handed> {
        let request = NewContextRequest {
            session: agent,
            task,
        };
        request.check()?;
        self.hand(&AGENT_CONTEXT, &request, stop)
    }

    /// Looks one thing up. The lookup can use the IDs and tokens of the session. `pending`
    /// are files that nobody has committed, for an impact.
    pub fn look_for_agent(
        &self,
        agent: &AgentSession,
        lookup: &NewLookup,
        pending: &[NewPendingFile],
        stop: &Stop,
    ) -> Result<Handed> {
        agent.check()?;
        lookup.check()?;
        check_pending(pending)?;
        let request = NewAgentLookup {
            session: agent,
            lookup,
            pending,
        };
        self.hand(&AGENT_LOOK, &request, stop)
    }

    fn hand(
        &self,
        operation: &Operation<Handed>,
        request: &impl Serialize,
        stop: &Stop,
    ) -> Result<Handed> {
        let body = json(request)?;
        patiently(stop, || {
            self.call(
                operation,
                Details {
                    body: Some(body.clone()),
                    ..Details::default()
                },
            )
        })
    }

    /// What a coding agent can look things up in.
    pub fn agent_sources(&self, agent: &AgentSession, stop: &Stop) -> Result<SourceReport> {
        agent.check()?;
        patiently(stop, || {
            self.call(
                &AGENT_SOURCES,
                Details {
                    query: &[
                        ("profile", Some(agent.profile.clone())),
                        ("session", Some(agent.id.to_string())),
                    ],
                    ..Details::default()
                },
            )
        })
    }
}

/// Some IDs, newest first, and where the next ones start.
type Ids = (Vec<Uuid>, Option<Text>);

fn find(
    what: &str,
    name: &ReviewName,
    page: impl Fn(usize, Option<&str>) -> Result<Ids>,
) -> Result<Uuid> {
    let missing = |why: String| Error::new(Kind::NotFound, "not_found", why);
    let prefix = match name {
        ReviewName::Id(id) => return Ok(*id),
        ReviewName::Latest => {
            let newest = page(1, None)?.0.into_iter().next();
            return newest.ok_or_else(|| missing(format!("there is no {what}")));
        }
        ReviewName::Prefix(prefix) => prefix,
    };
    let mut found = None;
    let (mut searched, mut before) = (0, None);
    while searched < SEARCHED {
        let (ids, next) = page(100, before.as_deref())?;
        searched += ids.len();
        for id in &ids {
            if id.to_string().starts_with(prefix) && found.replace(*id).is_some() {
                return Err(Error::invalid(format!(
                    "several {what}s start with {prefix}; use more of the ID"
                )));
            }
        }
        match next {
            Some(next) if !ids.is_empty() => before = Some(next.raw().to_owned()),
            _ => break,
        }
    }
    found.ok_or_else(|| missing(format!("no {what} you may see starts with {prefix}")))
}

/// Looks again and again until nothing more happens. Short outages are tolerated.
fn follow<T>(
    what: &str,
    limit: Option<Duration>,
    stop: &Stop,
    mut look: impl FnMut() -> Result<(ReviewState, T)>,
) -> Result<T> {
    let start = Instant::now();
    let mut heard = start;
    loop {
        match look() {
            Ok((state, found)) if state.is_final() => return Ok(found),
            Ok(_) => heard = Instant::now(),
            Err(error) if error.kind == Kind::Unavailable && heard.elapsed() < PATIENCE => {}
            Err(error) => return Err(error),
        }
        if limit.is_some_and(|limit| start.elapsed() >= limit) {
            return Err(Error::new(
                Kind::Unavailable,
                "still_running",
                format!("{what} is still running; waiting for it ended"),
            ));
        }
        // Quick work is shown quickly, and long work is not asked about needlessly.
        let pause = (start.elapsed() / 10).clamp(POLL_FAST, POLL_SLOW);
        stop.sleep(limit.map_or(pause, |limit| pause.min(limit)))?;
    }
}

const POLL_FAST: Duration = Duration::from_millis(500);
const POLL_SLOW: Duration = Duration::from_secs(3);

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_placeholder_of_a_path_is_filled_in_order() {
        assert_eq!(filled("/v1/me", &[]), "/v1/me");
        assert_eq!(filled("/a/{x}", &["1"]), "/a/1");
        assert_eq!(filled("/a/{x}/b/{y}", &["{y}", "2"]), "/a/{y}/b/2");
        assert_eq!(filled("/a/{x}/{y}/c", &["1", "2"]), "/a/1/2/c");
    }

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
