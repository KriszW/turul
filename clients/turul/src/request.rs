use clap::Subcommand;
use serde_json::{Value, to_value};
use turul_sdk::{NewReview, Server};

use crate::Result;

#[derive(Subcommand)]
pub enum Request {
    /// Show the authenticated user and profile.
    Me,
    /// List the context profiles available to this account.
    Profiles,
    /// Compare one changed text file against the pinned base (human-only).
    Diff {
        id: String,
        #[arg(long, default_value_t = 0)]
        file: usize,
    },
    /// Queue a review between two Git references.
    #[command(name = "review", visible_alias = "submit")]
    Submit {
        #[arg(long, default_value_t = NewReview::default().profile)]
        profile: String,
        #[arg(long, default_value_t = NewReview::default().base)]
        base: String,
        #[arg(long, default_value_t = NewReview::default().head)]
        head: String,
    },
    /// List review jobs.
    #[command(visible_aliases = ["reviews", "status"])]
    Jobs,
    /// Show job status, findings and errors.
    #[command(visible_alias = "show")]
    Findings { id: String },
    /// Show usage records.
    Usage {
        #[arg(long)]
        summary: bool,
    },
    /// Show graph nodes and edges for a review.
    Graph { id: String },
    /// Search a review graph.
    Search { id: String, query: String },
    /// Inspect the impact of a graph query.
    Impact { id: String, query: String },
}

impl Request {
    pub fn execute(self) -> Result<Value> {
        let api = Server::from_env()?.connect()?;
        Ok(match self {
            Self::Me => to_value(api.me()?)?,
            Self::Profiles => to_value(api.profiles()?)?,
            Self::Diff { id, file } => to_value(api.diff(&id, file)?)?,
            Self::Submit {
                profile,
                base,
                head,
            } => to_value(api.submit(&NewReview {
                profile,
                base,
                head,
            })?)?,
            Self::Jobs => Value::Array(api.reviews()?),
            Self::Findings { id } => to_value(api.review(&id)?)?,
            Self::Usage { summary: true } => Value::Array(api.usage_summary()?),
            Self::Usage { summary: false } => Value::Array(api.usage()?),
            Self::Graph { id } => to_value(api.graph(&id)?)?,
            Self::Search { id, query } => Value::Array(api.search(&id, &query)?),
            Self::Impact { id, query } => Value::Array(api.impact(&id, &query)?),
        })
    }
}
