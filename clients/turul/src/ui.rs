use std::{
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
};

use serde_json::Value;
use turul_sdk::NewReview;

use crate::Request;

#[derive(Clone, Copy, PartialEq)]
pub enum Page {
    Jobs,
    Submit,
    Findings,
    Usage,
    Graph,
    Search,
    Impact,
    Me,
}

impl Page {
    pub const ALL: [Self; 8] = [
        Self::Jobs,
        Self::Submit,
        Self::Findings,
        Self::Usage,
        Self::Graph,
        Self::Search,
        Self::Impact,
        Self::Me,
    ];

    pub fn name(self) -> &'static str {
        match self {
            Self::Jobs => "Jobs",
            Self::Submit => "Submit",
            Self::Findings => "Findings",
            Self::Usage => "Usage",
            Self::Graph => "Graph",
            Self::Search => "Search",
            Self::Impact => "Impact",
            Self::Me => "Account",
        }
    }
}

type Response = std::result::Result<Value, String>;

#[derive(Default)]
pub struct View {
    pub selected: usize,
    review: NewReview,
    id: String,
    query: String,
    pending: Option<Receiver<Response>>,
    pub output: String,
    pub failed: bool,
}

impl View {
    pub fn page(&self) -> Page {
        Page::ALL[self.selected]
    }

    pub fn fields(&mut self) -> Vec<(&'static str, &mut String)> {
        match self.page() {
            Page::Submit => vec![
                ("Profile", &mut self.review.profile),
                ("Base", &mut self.review.base),
                ("Head", &mut self.review.head),
            ],
            Page::Findings | Page::Graph => vec![("Review ID", &mut self.id)],
            Page::Search | Page::Impact => {
                vec![("Review ID", &mut self.id), ("Query", &mut self.query)]
            }
            Page::Me | Page::Jobs | Page::Usage => vec![],
        }
    }

    pub fn busy(&self) -> bool {
        self.pending.is_some()
    }

    pub fn select(&mut self, index: usize) {
        if !self.busy() && index != self.selected {
            self.selected = index;
            self.output.clear();
            self.failed = false;
        }
    }

    pub fn run(&mut self) {
        if self.busy() {
            return;
        }
        if let Some((label, _)) = self.fields().into_iter().find(|(_, s)| s.trim().is_empty()) {
            self.output = format!("{label} is required.");
            self.failed = true;
            return;
        }
        let request = match self.page() {
            Page::Me => Request::Me,
            Page::Jobs => Request::Jobs,
            Page::Submit => Request::Submit {
                profile: self.review.profile.clone(),
                base: self.review.base.clone(),
                head: self.review.head.clone(),
            },
            Page::Findings => Request::Findings {
                id: self.id.clone(),
            },
            Page::Usage => Request::Usage { summary: true },
            Page::Graph => Request::Graph {
                id: self.id.clone(),
            },
            Page::Search => Request::Search {
                id: self.id.clone(),
                query: self.query.clone(),
            },
            Page::Impact => Request::Impact {
                id: self.id.clone(),
                query: self.query.clone(),
            },
        };
        self.failed = false;
        self.output = "Working…".into();
        let (tx, rx) = mpsc::channel();
        self.pending = Some(rx);
        thread::spawn(move || {
            let _ = tx.send(request.execute().map_err(|error| error.to_string()));
        });
    }

    pub fn poll(&mut self) {
        let Some(rx) = &self.pending else { return };
        let response = match rx.try_recv() {
            Ok(response) => response,
            Err(TryRecvError::Empty) => return,
            Err(TryRecvError::Disconnected) => Err("Request interrupted.".into()),
        };
        self.pending = None;
        self.failed = response.is_err();
        self.output = match response {
            Ok(value) => {
                if self.page() == Page::Submit
                    && let Some(id) = value["id"].as_str()
                {
                    self.id = id.to_owned();
                }
                serde_json::to_string_pretty(&value).unwrap_or_default()
            }
            Err(message) => message,
        };
    }
}
