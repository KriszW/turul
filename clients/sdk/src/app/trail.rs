//! Things that are opened one from another, such as the source of an answer.

use uuid::Uuid;

use super::{App, Ends, Load, is_end};
use crate::describe::wanted;
use crate::models::{Found, Item, Tool};
use crate::requests::NewLookup;
use crate::text::Text;

/// How a page was reached, so that it can be read again.
#[derive(Clone, Debug, PartialEq)]
enum What {
    Lookup(NewLookup),
    /// Something that an answer cites, by its question and its ID there.
    Evidence(Uuid, Text),
}

/// One thing that was opened, or everything that a lookup found.
pub struct Page {
    pub title: String,
    pub found: Load<Found>,
    profile: String,
    what: What,
    ends: Ends,
}

impl Page {
    pub fn items(&self) -> &[Item] {
        let found = self.found.value.as_ref();
        found.map_or(&[], |found| found.items.as_slice())
    }

    /// What opens one of the things that were found. Nothing does when the page already
    /// is that thing.
    pub fn opens(&self, index: usize) -> Option<NewLookup> {
        let lookup = NewLookup::from(&self.items().get(index)?.open);
        let is_alone = self.items().len() == 1;
        let is_here = match &self.what {
            // Rows, files and states are opened by what found them.
            What::Lookup(here) if is_alone && here.tool == lookup.tool => true,
            What::Lookup(here) => *here == lookup || here.tool == Tool::Open,
            What::Evidence(..) => is_alone,
        };
        (!is_here).then_some(lookup)
    }

    /// What brings one of the things along with a question.
    pub fn brings(&self, index: usize) -> Option<NewLookup> {
        Some(NewLookup::from(&self.items().get(index)?.open))
    }

    /// The profile that it was found with.
    pub fn profile(&self) -> &str {
        &self.profile
    }

    /// The only file on the page, if some of its lines are missing.
    fn file(&self) -> Option<&Item> {
        match self.items() {
            [item] if item.kind == "file" && item.cut && item.first > 0 => Some(item),
            _ => None,
        }
    }

    /// The lines after those that are shown.
    pub fn further(&self) -> Option<NewLookup> {
        let item = self.file().filter(|item| item.last < item.total)?;
        Some(NewLookup {
            first: item.last + 1,
            last: 0,
            about: String::new(),
            ..NewLookup::from(&item.open)
        })
    }

    /// The file from its first line, when only later ones are shown.
    pub fn whole(&self) -> Option<NewLookup> {
        let item = self.file().filter(|item| item.first > 1)?;
        Some(NewLookup {
            first: 0,
            last: 0,
            about: String::new(),
            ..NewLookup::from(&item.open)
        })
    }
}

impl App {
    /// What is being looked at, on top of everything else.
    pub fn page(&self) -> Option<&Page> {
        self.trail.last()
    }

    /// How many pages were opened, one from another.
    pub fn depth(&self) -> usize {
        self.trail.len()
    }

    fn push(&mut self, title: String, profile: String, what: What) {
        self.notice = None;
        self.trail.push(Page {
            title,
            found: Load::default(),
            profile,
            what,
            ends: Ends::default(),
        });
        self.refresh_page();
    }

    /// Looks up what the finder says.
    pub fn look_up(&mut self) {
        let profile = self.profile_here().to_owned();
        if profile.is_empty() {
            self.finder.error = self.no_profile();
            return;
        }
        match self.finder.request() {
            Ok(lookup) => {
                self.finder.error = None;
                self.push(wanted(&lookup), profile, What::Lookup(lookup));
            }
            Err(error) => self.finder.error = Some(error),
        }
    }

    /// Opens something that the answer on the screen cites.
    pub fn open_citation(&mut self, index: usize) {
        let open = self.open.as_ref();
        let answer = open.and_then(|open| Some((open.id, open.answer()?)));
        let Some((question, answer)) = answer else {
            return;
        };
        if let Some(citation) = answer.citations.get(index) {
            let id = citation.id.clone();
            self.open_evidence(question, &id);
        }
    }

    /// Opens something that was found for a question of the conversation, by its ID there.
    pub fn open_evidence(&mut self, question: Uuid, id: &Text) {
        let Some(open) = self.opened(question) else {
            return;
        };
        let (Some(answer), Some(of)) = (open.answer(), &open.question.value) else {
            return;
        };
        let cited = answer.citations.iter().find(|one| one.id == *id);
        let shown = open.shown.value.iter().flat_map(|report| &report.shown);
        let about = cited.map(|citation| citation.about());
        let about = about.or_else(|| Some(shown.into_iter().find(|one| one.id == *id)?.about()));
        let title = match about {
            Some(about) => format!("{}: {}", id.line(), open.read(&about)),
            None => id.line(),
        };
        let profile = of.profile.raw().to_owned();
        self.push(title, profile, What::Evidence(question, id.clone()));
    }

    /// Opens one of the things on the page.
    pub fn open_item(&mut self, index: usize) {
        let Some(page) = self.trail.last() else {
            return;
        };
        if let (Some(lookup), Some(item)) = (page.opens(index), page.items().get(index)) {
            self.push(item.heading(), page.profile.clone(), What::Lookup(lookup));
        }
    }

    /// Reads another part of the file on the page.
    pub fn open_part(&mut self, lookup: NewLookup) {
        let Some(page) = self.trail.last() else {
            return;
        };
        let title = page.items().first().map(Item::heading).unwrap_or_default();
        self.push(title, page.profile.clone(), What::Lookup(lookup));
    }

    /// Closes every page.
    pub fn close_pages(&mut self) {
        self.trail.clear();
    }

    /// Goes back to where the page was opened. Returns false when there is no page.
    pub fn back(&mut self) -> bool {
        self.notice = None;
        self.trail.pop().is_some()
    }

    /// Reads the page again. The first time that a profile is used, the server reads whole
    /// repositories, which can take minutes.
    pub fn refresh_page(&mut self) {
        let Some(page) = self.trail.last_mut() else {
            return;
        };
        page.ends = Ends::default();
        let ticket = page.found.begin();
        let (stop, what, profile) = (page.ends.stop(), page.what.clone(), page.profile.clone());
        self.run(
            move |client| match what {
                What::Lookup(lookup) => client.look(&profile, &lookup, &stop),
                What::Evidence(question, id) => client.open_evidence(question, id.raw(), &stop),
            },
            move |app, result| {
                let mut pages = app.trail.iter_mut();
                let Some(page) = pages.find(|page| page.found.awaits(ticket)) else {
                    return;
                };
                match result {
                    Err(error) if is_end(&error) => app.leave(&error),
                    result => page.found.finish(result),
                }
            },
        );
    }

    /// Fetches what the chosen profile can look things up in, unless that has been done.
    /// It is cheap to call whenever the list is drawn.
    pub fn need_sources(&mut self) {
        let profile = self.profile_here();
        if profile.is_empty() {
            return;
        }
        if self.sources_of != profile {
            self.sources_of = profile.to_owned();
            self.sources = Load::default();
        }
        if self.sources.is_untouched() {
            self.refresh_sources();
        }
    }

    pub fn refresh_sources(&mut self) {
        self.sources_end = Ends::default();
        let (profile, stop) = (self.sources_of.clone(), self.sources_end.stop());
        self.load(
            |app| Some(&mut app.sources),
            move |client| client.sources(&profile, &stop),
            |_| {},
        );
    }
}

#[cfg(test)]
mod tests {
    use serde_json::{Value, json};

    use super::*;

    fn page(what: What, items: Value) -> Page {
        let mut found = Load::default();
        found.finish(Ok(serde_json::from_value(
            json!({"items": items, "gaps": [], "cut": false}),
        )
        .expect("what was found")));
        Page {
            title: String::new(),
            found,
            profile: "company".into(),
            what,
            ends: Ends::default(),
        }
    }

    fn file(first: u64, last: u64, total: u64) -> Value {
        json!({"kind": "file", "source": "orders", "title": "a.md", "place": "a.md",
            "text": "x", "first": first, "last": last, "total": total,
            "cut": first > 1 || last < total,
            "open": {"tool": "open", "reference": "a.md", "sources": ["orders"],
                "first": first, "last": last, "about": "x"}})
    }

    #[test]
    fn a_page_does_not_open_itself() {
        let search = What::Lookup(NewLookup::search("x"));
        let found = page(search, json!([file(1, 3, 3), file(1, 3, 3)]));
        assert_eq!(found.opens(1).unwrap().reference, "a.md");
        assert_eq!(found.opens(2), None);
        let opened = What::Lookup(NewLookup::open("a.md"));
        assert_eq!(page(opened, json!([file(1, 3, 3)])).opens(0), None);
        let cited = || What::Evidence(Uuid::nil(), "e1".into());
        assert_eq!(page(cited(), json!([file(1, 3, 3)])).opens(0), None);
        let two = page(cited(), json!([file(1, 3, 3), file(4, 5, 9)]));
        assert!(two.opens(0).is_some());

        let rows = |source: &str| {
            json!({"kind": "rows", "source": source, "title": "requests", "place": "requests",
                "open": {"tool": "rows", "table": "requests", "sources": [source]}})
        };
        let mut asked = NewLookup::new(Tool::Rows);
        asked.table = "requests".into();
        let asked = || What::Lookup(asked.clone());
        assert_eq!(page(asked(), json!([rows("logs")])).opens(0), None);
        let both = page(asked(), json!([rows("logs"), rows("audit")]));
        assert_eq!(both.opens(1).unwrap().sources, ["audit"]);
    }

    #[test]
    fn the_rest_of_a_file_can_be_read() {
        let of = |item: Value| page(What::Lookup(NewLookup::open("a.md")), json!([item]));
        let middle = of(file(3, 9, 40));
        let further = middle.further().unwrap();
        assert_eq!((further.first, further.last, &*further.about), (10, 0, ""));
        assert_eq!(further.sources, ["orders"]);
        let whole = middle.whole().unwrap();
        assert_eq!((whole.first, whole.last), (0, 0));
        let start = of(file(1, 9, 40));
        assert!(start.further().is_some() && start.whole().is_none());
        let end = of(file(3, 40, 40));
        assert!(end.further().is_none() && end.whole().is_some());
        let all = of(file(1, 40, 40));
        assert!(all.further().is_none() && all.whole().is_none());
    }
}
