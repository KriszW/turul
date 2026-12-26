//! Asking for reviews and showing them.

use std::path::PathBuf;
use std::time::Duration;

use serde::Serialize;
use turul_sdk::describe::{short, when};
use turul_sdk::error::Result;
use turul_sdk::git::Uncommitted;
use turul_sdk::models::{Review, ReviewState, Severity};
use turul_sdk::requests::{NewReview, NewSelection};
use turul_sdk::{Client, Error, Kind, ReviewName, Stop};
use uuid::Uuid;

use crate::accounts::only_profile;
use crate::args::{Judging, ReviewArguments};
use crate::output::{Progress, note, print, print_json, table};
use crate::text;

pub const FAILED: u8 = 6;
pub const FOUND: u8 = 7;

// --- asking ----------------------------------------------------------------------------

/// A review, with the local work that was sent along.
#[derive(Serialize)]
struct Answer<'a> {
    #[serde(flatten)]
    review: &'a Review,
    #[serde(skip_serializing_if = "Option::is_none")]
    uncommitted: Option<&'a Uncommitted>,
}

pub fn review(client: &Client, arguments: ReviewArguments, json: bool) -> Result<u8> {
    let selection = arguments.change.unwrap_or(NewSelection {
        change: None,
        base: arguments.base,
        head: arguments.head,
    });
    if !arguments.uncommitted && selection == NewSelection::default() {
        return Err(Error::invalid(
            "say what to review: a change number, --base and --head, or --uncommitted",
        ));
    }
    let uncommitted = if arguments.uncommitted {
        let directory = arguments.repo.unwrap_or_else(|| PathBuf::from("."));
        let head = selection.head.as_deref();
        Some(Uncommitted::read(&directory, head)?)
    } else {
        None
    };
    let profile = match arguments.profile {
        Some(profile) => profile,
        None => only_profile(client)?,
    };
    let mut review = NewReview::new(profile, selection);
    review.tickets = arguments.tickets;
    for (name, selection) in arguments.related {
        if review.related.insert(name.clone(), selection).is_some() {
            return Err(Error::invalid(format!("{name} is related twice")));
        }
    }
    if let Some(work) = &uncommitted {
        if !json {
            describe_work(work);
        }
        work.add_to(&mut review)?;
    }
    let started = client.submit(&review, arguments.submission_key.as_deref())?;
    if arguments.no_wait {
        if json {
            print_json(&Answer {
                review: &started,
                uncommitted: uncommitted.as_ref(),
            })?;
        } else {
            print(&format!("{}\n", started.id))?;
        }
        return Ok(0);
    }
    if !json {
        note(&format!(
            "Review {} has been accepted. Ctrl-C stops waiting, not the review.",
            short(started.id)
        ));
    }
    let done = wait(client, started.id, arguments.judging.timeout, json)?;
    if json {
        print_json(&Answer {
            review: &done,
            uncommitted: uncommitted.as_ref(),
        })?;
    } else {
        print(&text::review(&done, false))?;
    }
    judge(&done, arguments.judging.fail_on.map(Severity::from))
}

fn describe_work(work: &Uncommitted) {
    note(&format!("Sending {}:", work.summary()));
    for file in &work.files {
        note(&format!("  {}", file.about()));
    }
    for skipped in &work.skipped {
        note(&format!("  {}", skipped.about()));
    }
}

fn wait(client: &Client, review: Uuid, limit: Option<Duration>, json: bool) -> Result<Review> {
    let mut progress = Progress::new(json);
    client.wait(review, limit, &Stop::default(), &mut |review| {
        if !review.state.is_final() {
            progress.tell(&review.outcome());
        }
    })
}

/// How the command ends. A result that cannot be seen never counts as clean.
fn judge(review: &Review, fail_on: Option<Severity>) -> Result<u8> {
    if review.state != ReviewState::Completed {
        return Ok(if review.state.is_final() { FAILED } else { 0 });
    }
    let Some(level) = fail_on else { return Ok(0) };
    let Some(result) = &review.result else {
        return Err(Error::new(
            Kind::Denied,
            "withheld",
            "the findings are withheld, so nobody can tell whether there are any",
        ));
    };
    let found = result.findings.iter().any(|f| f.severity >= level);
    Ok(if found { FOUND } else { 0 })
}

// --- showing ---------------------------------------------------------------------------

pub fn list(client: &Client, limit: u16, before: Option<&str>, json: bool) -> Result<()> {
    let page = client.reviews(limit.into(), before)?;
    if json {
        return print_json(&page);
    }
    if page.reviews.is_empty() {
        return print("There are no reviews.\n");
    }
    let rows: Vec<_> = page
        .reviews
        .iter()
        .map(|review| {
            vec![
                short(review.id),
                when(review.created_at),
                review.profile.line(),
                review.heading(),
                review.outcome(),
            ]
        })
        .collect();
    print(&table(
        &["REVIEW", "ASKED", "PROFILE", "CHANGE", "RESULT"],
        &rows,
    ))?;
    if let Some(next) = page.next {
        note(&format!("More: turul reviews --before {}", next.line()));
    }
    Ok(())
}

pub fn show(
    client: &Client,
    name: &ReviewName,
    (all, waits): (bool, bool),
    judging: &Judging,
    json: bool,
) -> Result<u8> {
    let id = client.find(name)?;
    let review = if waits {
        wait(client, id, judging.timeout, json)?
    } else {
        client.review(id)?
    };
    if json {
        print_json(&review)?;
    } else {
        print(&text::review(&review, all))?;
    }
    let fail_on = judging.fail_on.map(Severity::from);
    if waits || fail_on.is_some() {
        judge(&review, fail_on)
    } else {
        Ok(0)
    }
}

pub fn diff(
    client: &Client,
    name: &ReviewName,
    source: Option<&str>,
    path: Option<&str>,
    json: bool,
) -> Result<()> {
    let diff = client.diff(client.find(name)?, source, path)?;
    if json {
        return print_json(&diff);
    }
    print(&text::diff(&diff))
}

pub fn graph(
    client: &Client,
    name: &ReviewName,
    focus: Option<&str>,
    depth: Option<u8>,
    json: bool,
) -> Result<()> {
    let graph = client.graph(client.find(name)?, focus, depth)?;
    if json {
        return print_json(&graph);
    }
    print(&text::graph(&graph))
}

/// What was used for one question or review, or for all of them.
pub fn usage(client: &Client, job: Option<Uuid>, limit: u16, json: bool) -> Result<()> {
    let report = client.usage(job, limit.into())?;
    if json {
        return print_json(&report);
    }
    print(&text::usage(&report))
}
