//! Signing in and linking accounts.

use std::io::{BufRead, IsTerminal, Write as _};

use jiff::Timestamp;
use serde::{Deserialize, Serialize};
use turul_sdk::accounts::{LinkGroup, LinkPlan};
use turul_sdk::describe::{NO_ACCOUNTS, Remedy, count};
use turul_sdk::error::Result;
use turul_sdk::models::{Account, CredentialKind, SignInMethod};
use turul_sdk::requests::Credential;
use turul_sdk::{Client, Error, Kind, Prompt, Secret, Stop, Text};

use crate::args::AccountAction;
use crate::output::{self, note, print, print_json, table};

/// Shows where to agree. Everything goes to standard error, so that standard output
/// holds only results.
fn show(purpose: &str, prompt: &Prompt, open: bool) {
    note(&format!(
        "{purpose}, open {} and enter the code {}",
        prompt.page, prompt.code
    ));
    if let Some(page) = &prompt.direct_page {
        note(&format!("or open {page}"));
    }
    if open {
        let page = prompt.direct_page.as_ref().unwrap_or(&prompt.page);
        if !turul_sdk::sign_in::open_in_browser(page) {
            note("No browser could be opened.");
        }
    }
    note(&format!(
        "Waiting for you to agree. The code lasts {}.",
        count(prompt.lasts.as_secs().div_ceil(60), "minute")
    ));
}

pub fn login(client: &Client, open: bool, json: bool) -> Result<()> {
    let me = match client.sign_in_method()?.method {
        SignInMethod::Oidc => client.sign_in(
            &mut |prompt| show("To sign in", prompt, open),
            &Stop::default(),
        )?,
        SignInMethod::Token => {
            note("This server takes a token that its administrator handed out.");
            let token = Typed::new().field("Token", true)?;
            client.sign_in_with_token(Secret::new(token))?
        }
    };
    if json {
        return print_json(&me);
    }
    print(&format!(
        "Signed in to {} as {}.\n",
        client.server().origin(),
        me.subject.line()
    ))?;
    // Only a hint, so a failure here is not one of signing in.
    if let Ok(plan) = client
        .accounts()
        .and_then(|accounts| LinkPlan::new(&accounts, &[]))
        && !plan.is_empty()
    {
        note(&format!(
            "{} not linked yet. Link with \"turul accounts link\".",
            count(plan.len() as u64, "account")
        ));
    }
    Ok(())
}

pub fn logout(client: &Client, json: bool) -> Result<()> {
    let found = client.sign_out()?;
    if json {
        return print_json(&serde_json::json!({ "signed_out": found }));
    }
    print(if found {
        "Signed out.\n"
    } else {
        "You were not signed in.\n"
    })
}

/// What happened to one account.
#[derive(Serialize)]
struct Outcome {
    account: Text,
    ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    problem: Option<Text>,
}

/// Collects what happened to several accounts. One failure does not stop the others,
/// but it decides how the command ends.
struct Report {
    json: bool,
    total: usize,
    done: &'static str,
    outcomes: Vec<Outcome>,
    first: Option<Error>,
}

impl Report {
    fn new(json: bool, total: usize, done: &'static str) -> Self {
        Self {
            json,
            total,
            done,
            outcomes: Vec::new(),
            first: None,
        }
    }

    fn add(&mut self, account: &Text, outcome: Result<()>) -> Result<()> {
        let problem = outcome.as_ref().err().map(|error| error.message.clone());
        if !self.json {
            match &problem {
                None => print(&format!("{}: {}\n", account.line(), self.done))?,
                Some(problem) if self.total > 1 => {
                    note(&format!("{}: {problem}", account.line()));
                }
                // The only problem is what the command ends with.
                Some(_) => {}
            }
        }
        self.outcomes.push(Outcome {
            account: account.clone(),
            ok: outcome.is_ok(),
            problem,
        });
        if let Err(error) = outcome {
            self.first.get_or_insert(error);
        }
        Ok(())
    }

    fn finish(self) -> Result<()> {
        if self.json {
            print_json(&self.outcomes)?;
        }
        let failed = self.outcomes.iter().filter(|outcome| !outcome.ok).count();
        match self.first {
            None => Ok(()),
            Some(error) if self.total == 1 => Err(error),
            Some(error) => Err(Error::new(
                error.kind,
                &error.code,
                format!(
                    "{} of {} failed; the first problem: {}",
                    failed,
                    count(self.outcomes.len() as u64, "account"),
                    error.message
                ),
            )),
        }
    }
}

pub fn accounts(client: &Client, action: AccountAction, json: bool) -> Result<()> {
    match action {
        AccountAction::List => list(&client.accounts()?, json),
        AccountAction::Link {
            names,
            kind,
            expires_at,
            open,
        } => {
            let accounts = client.accounts()?;
            let mut plan = LinkPlan::new(&accounts, &names)?;
            if kind.is_some() || expires_at.is_some() {
                // Asking for a typed credential replaces the sign-in.
                let groups = std::mem::take(&mut plan.sign_ins);
                let named = groups.iter().flat_map(|group| &group.accounts);
                let named: Vec<_> = named
                    .filter_map(|name| accounts.iter().find(|account| account.name == *name))
                    .cloned()
                    .collect();
                plan.typed.extend(named);
            }
            let kind = kind.map(CredentialKind::from);
            link(client, &plan, kind, expires_at, open, json)
        }
        AccountAction::Unlink { names } => {
            let mut report = Report::new(json, names.len(), "unlinked");
            for name in names {
                let outcome = client.unlink(&name);
                report.add(&name.into(), outcome)?;
            }
            report.finish()
        }
        AccountAction::Check { names } => {
            let names: Vec<Text> = if names.is_empty() {
                let accounts = client.accounts()?.into_iter();
                accounts
                    .filter(|account| account.linked)
                    .map(|account| account.name)
                    .collect()
            } else {
                names.into_iter().map(Text::from).collect()
            };
            if names.is_empty() && !json {
                note("No account is linked.");
            }
            let mut report = Report::new(json, names.len(), "works");
            for name in names {
                let outcome = client.check(name.raw());
                report.add(&name, outcome)?;
            }
            report.finish()
        }
    }
}

fn list(accounts: &[Account], json: bool) -> Result<()> {
    if json {
        return print_json(&accounts);
    }
    if accounts.is_empty() {
        return print(&format!("{NO_ACCOUNTS}\n"));
    }
    let rows: Vec<_> = accounts
        .iter()
        .map(|account| {
            vec![
                account.name.line(),
                format!("{} ({})", account.kind.line(), account.purpose),
                account.standing(),
                account.way(),
            ]
        })
        .collect();
    print(&table(&["ACCOUNT", "FOR", "STATE", "LINKED BY"], &rows))
}

fn link(
    client: &Client,
    plan: &LinkPlan,
    kind: Option<CredentialKind>,
    expires_at: Option<Timestamp>,
    open: bool,
    json: bool,
) -> Result<()> {
    if plan.is_empty() {
        if json {
            return print_json(&[(); 0]);
        }
        return print("Every account is linked.\n");
    }
    let mut report = Report::new(json, plan.len(), "linked");
    for group in &plan.sign_ins {
        let names = names(group);
        let mut show = |prompt: &Prompt| show(&format!("To link {names}"), prompt, open);
        match client.link_group(group, &mut show, &Stop::default()) {
            Ok(linked) => {
                for linked in linked {
                    report.add(&linked.account, linked.outcome)?;
                }
            }
            Err(error) if error.remedy() == Some(Remedy::SignIn) => return Err(error),
            Err(error) => {
                for account in &group.accounts {
                    report.add(account, Err(error.clone()))?;
                }
            }
        }
    }
    let mut typed = Typed::new();
    for account in &plan.typed {
        let outcome = if !typed.terminal && plan.typed.len() > 1 {
            Err(Error::invalid(
                "needs a typed credential; name this account alone to read it from standard input",
            ))
        } else {
            typed
                .credential(account, kind, expires_at)
                .and_then(|credential| client.link(account.name.raw(), &credential))
        };
        report.add(&account.name, outcome)?;
    }
    report.finish()
}

fn names(group: &LinkGroup) -> String {
    let names: Vec<_> = group.accounts.iter().map(Text::line).collect();
    names.join(", ")
}

/// Reads what a person types. Secrets are never shown and never arguments, because
/// arguments end up in histories and process lists.
struct Typed {
    terminal: bool,
}

/// What tools such as `aws configure export-credentials` print.
#[derive(Deserialize)]
#[serde(rename_all = "PascalCase")]
struct ProcessCredentials {
    access_key_id: String,
    secret_access_key: Secret,
    session_token: Secret,
    #[serde(default)]
    expiration: Option<Timestamp>,
}

impl Typed {
    fn new() -> Self {
        Self {
            terminal: std::io::stdin().is_terminal(),
        }
    }

    fn field(&mut self, label: &str, secret: bool) -> Result<String> {
        let unreadable =
            |error: std::io::Error| Error::local(format!("the input cannot be read: {error}"));
        if self.terminal && secret {
            let prompt = format!("{label} (not shown): ");
            let typed = rpassword::prompt_password(prompt).map_err(unreadable)?;
            return Ok(typed.trim().to_owned());
        }
        if self.terminal {
            let _ = write!(std::io::stderr(), "{label}: ");
        }
        let mut line = String::new();
        let read = std::io::stdin().lock().read_line(&mut line);
        if read.map_err(unreadable)? == 0 {
            return Err(Error::invalid(format!(
                "the {} is missing on standard input",
                label.to_lowercase()
            )));
        }
        Ok(line.trim().to_owned())
    }

    fn credential(
        &mut self,
        account: &Account,
        kind: Option<CredentialKind>,
        expires_at: Option<Timestamp>,
    ) -> Result<Credential> {
        let kind = match (kind, &account.accepts[..]) {
            (Some(kind), accepted) if accepted.contains(&kind) => kind,
            (None, [only]) => *only,
            (_, accepted) => {
                let accepted: Vec<_> = accepted.iter().map(|kind| kind.as_str()).collect();
                return Err(Error::invalid(format!(
                    "{} takes {}; choose with --kind",
                    account.name.line(),
                    accepted.join(" or ")
                )));
            }
        };
        if self.terminal {
            note(&format!(
                "{} needs a {kind} credential.",
                account.name.line()
            ));
        }
        let mut values = Vec::new();
        for (label, secret) in kind.fields() {
            let value = self.field(label, *secret)?;
            if kind == CredentialKind::Aws && values.is_empty() && value.starts_with('{') {
                return process_credentials(value);
            }
            values.push(value);
        }
        let mut values = values.into_iter();
        let mut next = || values.next().unwrap_or_default();
        let credential = match kind {
            CredentialKind::Bearer => Credential::Bearer {
                token: Secret::new(next()),
                refresh_token: None,
                expires_at,
            },
            CredentialKind::Basic => Credential::Basic {
                username: next(),
                password: Secret::new(next()),
                expires_at,
            },
            CredentialKind::Aws => Credential::Aws {
                access_key_id: next(),
                secret_access_key: Secret::new(next()),
                session_token: Secret::new(next()),
                expires_at,
            },
        };
        credential.check()?;
        Ok(credential)
    }
}

fn process_credentials(mut text: String) -> Result<Credential> {
    let invalid = || {
        Error::new(
            Kind::Invalid,
            "invalid",
            "that is not a set of AWS credentials",
        )
    };
    let complete = serde_json::from_str::<serde::de::IgnoredAny>(&text).is_ok();
    if !complete {
        let rest = std::io::read_to_string(std::io::stdin().lock()).map_err(|_| invalid())?;
        text.push('\n');
        text += &rest;
    }
    let found: ProcessCredentials = serde_json::from_str(&text).map_err(|_| invalid())?;
    let credential = Credential::Aws {
        access_key_id: found.access_key_id,
        secret_access_key: found.secret_access_key,
        session_token: found.session_token,
        expires_at: found.expiration,
    };
    credential.check()?;
    Ok(credential)
}

pub fn whoami(client: &Client, json: bool) -> Result<()> {
    let me = client.me()?;
    if json {
        return print_json(&me);
    }
    let profiles: Vec<_> = me.profiles.iter().map(Text::line).collect();
    print(&format!(
        "{} on {}\nWorkspace  {} ({})\nProfiles   {}\n",
        me.subject.line(),
        client.server().origin(),
        me.workspace.line(),
        me.workspace_revision.line(),
        if profiles.is_empty() {
            "none".to_owned()
        } else {
            profiles.join(", ")
        },
    ))
}

#[derive(Serialize)]
struct Status {
    server: String,
    ready: bool,
    checks: std::collections::BTreeMap<Text, bool>,
    signed_in_as: Option<Text>,
}

/// Tells about the server first, because nothing else works without it.
pub fn status(client: &Client, json: bool) -> Result<()> {
    let ready = client.ready()?;
    let me = match client.me() {
        Ok(me) => Some(me.subject),
        Err(error) if error.kind == Kind::NotSignedIn => None,
        Err(error) if ready.status != turul_sdk::models::HealthStatus::Ok => {
            note(&format!("Your sign-in cannot be checked now: {error}"));
            None
        }
        Err(error) => return Err(error),
    };
    let status = Status {
        server: client.server().origin().to_owned(),
        ready: ready.status == turul_sdk::models::HealthStatus::Ok,
        checks: ready.checks,
        signed_in_as: me,
    };
    if json {
        print_json(&status)?;
    } else {
        let mut text = format!(
            "{} is {}\n",
            status.server,
            if status.ready { "ready" } else { "not ready" }
        );
        for (name, works) in &status.checks {
            let state = if *works { "works" } else { "does not work" };
            text += &format!("  {} {state}\n", name.line());
        }
        text += &match &status.signed_in_as {
            Some(name) => format!("Signed in as {}\n", name.line()),
            None => "Not signed in\n".to_owned(),
        };
        print(&text)?;
    }
    if status.ready {
        Ok(())
    } else {
        Err(Error::unavailable("the server is not ready"))
    }
}

/// The profile of somebody who did not name one.
pub fn only_profile(client: &Client) -> Result<String> {
    let profiles = client.profiles()?;
    match &profiles[..] {
        [only] => Ok(only.name.raw().to_owned()),
        [] => Err(Error::new(
            Kind::Denied,
            "denied",
            "you may not use any profile",
        )),
        several => {
            let names: Vec<_> = several.iter().map(|profile| profile.name.line()).collect();
            Err(Error::invalid(format!(
                "choose a profile with --profile: {}",
                names.join(", ")
            )))
        }
    }
}

pub fn profiles(client: &Client, json: bool) -> Result<()> {
    let profiles = client.profiles()?;
    if json {
        return print_json(&profiles);
    }
    if profiles.is_empty() {
        return print("You may not use any profile.\n");
    }
    let join = |texts: &[Text]| {
        let texts: Vec<_> = texts.iter().map(Text::line).collect();
        texts.join(", ")
    };
    let mut text = String::new();
    for profile in &profiles {
        text += &format!(
            "{}{}{:#}  {}\n",
            output::BOLD,
            profile.name.line(),
            output::BOLD,
            profile.description.line()
        );
        text += &format!("  Reviews    {}\n", profile.source.line());
        if !profile.related.is_empty() {
            text += &format!("  Related    {}\n", join(&profile.related));
        }
        if !profile.context.is_empty() {
            text += &format!("  Context    {}\n", join(&profile.context));
        }
        let models = profile.reviewers.iter().chain(&profile.verifier);
        let models: Vec<_> = models.map(|model| model.model.line()).collect();
        text += &format!(
            "  Models     {}\n",
            if models.is_empty() {
                "none, only the built-in rules".to_owned()
            } else {
                models.join(", ")
            }
        );
        let model = profile.model.as_ref().map(|model| model.model.line());
        let nobody = || "no model, things can only be looked up".to_owned();
        text += &format!("  Questions  {}\n", model.unwrap_or_else(nobody));
        if !profile.missing_accounts.is_empty() {
            text += &format!("  Not linked {}\n", join(&profile.missing_accounts));
        }
    }
    print(&text)
}
