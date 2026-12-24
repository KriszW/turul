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
    Profiles,
    Diff,
}

impl Page {
    pub const ALL: [Self; 10] = [
        Self::Jobs,
        Self::Submit,
        Self::Findings,
        Self::Usage,
        Self::Graph,
        Self::Search,
        Self::Impact,
        Self::Me,
        Self::Profiles,
        Self::Diff,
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
            Self::Profiles => "Profiles",
            Self::Diff => "Diff",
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
    file: String,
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
            Page::Diff => vec![("Review ID", &mut self.id), ("File index", &mut self.file)],
            Page::Me | Page::Jobs | Page::Usage | Page::Profiles => vec![],
        }
    }

    pub fn busy(&self) -> bool {
        self.pending.is_some()
    }

    pub fn select(&mut self, index: usize) {
        if !self.busy() && index != self.selected {
            self.selected = index;
            if self.page() == Page::Diff && self.file.is_empty() {
                self.file = "0".into();
            }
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
            Page::Profiles => Request::Profiles,
            Page::Diff => {
                let Ok(file) = self.file.parse() else {
                    self.failed = true;
                    self.output = "Enter a file index starting at 0.".into();
                    return;
                };
                Request::Diff {
                    id: self.id.clone(),
                    file,
                }
            }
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
                    self.file.clear();
                }
                serde_json::to_string_pretty(&value).unwrap_or_default()
            }
            Err(message) => message,
        };
    }
}
