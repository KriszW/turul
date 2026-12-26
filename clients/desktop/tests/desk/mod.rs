//! The window without a screen, driven through what a screen reader sees.

use std::sync::Arc;
use std::time::{Duration, Instant};

use eframe::egui::{Event, Key, Modifiers, Vec2, accesskit::Role};
use egui_kittest::Harness;
use egui_kittest::kittest::{NodeT, Queryable};
use turul_desktop::{Choice, Desktop, Settings};
use turul_sdk::TokenStore;
use turul_sdk::text::is_hostile;

pub struct Desk {
    pub harness: Harness<'static, Desktop>,
}

/// Settings for a server that is known, with a token store of the test's choice.
pub fn settings(address: &str, ca_file: &str, store: Arc<dyn TokenStore>) -> Settings {
    Settings {
        server: Some(Choice {
            address: address.into(),
            ca_file: ca_file.into(),
        }),
        memory: None,
        open_store: Box::new(move || Ok(store.clone())),
    }
}

#[allow(dead_code)] // The journeys through the lab need less than the other tests.
impl Desk {
    pub fn open(settings: Settings) -> Self {
        let harness = Harness::builder()
            .with_size([1000.0, 700.0])
            .build_eframe(|cc| Desktop::new(&cc.egui_ctx, settings));
        Self { harness }
    }

    pub fn resize(&mut self, width: f32, height: f32) {
        self.harness.set_size(Vec2::new(width, height));
        self.harness.run_steps(3);
    }

    /// Everything that is in the window, one piece of text per line.
    pub fn texts(&mut self) -> String {
        self.harness.step();
        let mut texts = String::new();
        for node in self.harness.root().children_recursive() {
            let node = node.accesskit_node();
            for text in [node.label(), node.value()].into_iter().flatten() {
                texts += &text;
                texts.push('\n');
            }
        }
        assert!(
            !texts.chars().any(|c| c != '\n' && is_hostile(c)),
            "{texts:?}"
        );
        assert!(!texts.contains("-secret-"), "{texts}");
        texts
    }

    #[track_caller]
    pub fn until(&mut self, what: &str, holds: impl Fn(&str) -> bool) -> String {
        let start = Instant::now();
        loop {
            let texts = self.texts();
            if holds(&texts) {
                return texts;
            }
            let waited = start.elapsed();
            assert!(waited < Duration::from_secs(60), "never {what}:\n{texts}");
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    /// Waits until `text` is in the window.
    #[track_caller]
    pub fn sees(&mut self, text: &str) -> String {
        self.until(text, |texts| texts.contains(text))
    }

    /// Waits until `text` is not in the window any more.
    #[track_caller]
    pub fn loses(&mut self, text: &str) -> String {
        let what = format!("without {text}");
        self.until(&what, |texts| !texts.contains(text))
    }

    /// Clicks on the control with this name, as soon as it is there.
    #[track_caller]
    pub fn click(&mut self, name: &str) {
        self.until(name, |texts| texts.lines().any(|line| line == name));
        let window = self.harness.ctx.content_rect();
        let is_control = |role: Role| !matches!(role, Role::Label | Role::TextRun);
        let node = self
            .harness
            .query_all_by_label(name)
            .find(|node| is_control(node.accesskit_node().role()))
            .unwrap_or_else(|| panic!("nothing to click on is called {name}"));
        if window.contains_rect(node.rect()) {
            node.click();
        } else {
            node.click_accesskit();
        }
        self.harness.run_steps(2);
    }

    /// Clicks on the row of a list that says this.
    #[track_caller]
    pub fn click_row(&mut self, text: &str) {
        let is_row = |line: &str| line.contains(text) && line.contains("  ");
        let texts = self.until(text, |texts| texts.lines().any(is_row));
        let row = texts.lines().find(|line| is_row(line)).unwrap_or_default();
        self.click(row);
    }

    pub fn press(&mut self, key: Key) {
        self.press_with(Modifiers::NONE, key);
    }

    pub fn command(&mut self, key: Key) {
        self.press_with(Modifiers::COMMAND, key);
    }

    pub fn press_with(&mut self, modifiers: Modifiers, key: Key) {
        self.harness.key_press_modifiers(modifiers, key);
        self.harness.run_steps(2);
    }

    /// Types into whatever has the focus.
    pub fn types(&mut self, text: &str) {
        self.harness.event(Event::Text(text.into()));
        self.harness.step();
    }

    /// Puts the focus on the field with this name and types into it.
    #[track_caller]
    pub fn fill(&mut self, name: &str, text: &str) {
        self.sees(name);
        let field = self
            .harness
            .query_all_by_label(name)
            .find(|node| {
                let role = node.accesskit_node().role();
                matches!(
                    role,
                    Role::TextInput | Role::MultilineTextInput | Role::PasswordInput
                )
            })
            .unwrap_or_else(|| panic!("no field is called {name}"));
        field.focus();
        self.harness.run_steps(2);
        self.harness.key_press_modifiers(Modifiers::COMMAND, Key::A);
        self.harness.run_steps(2);
        self.types(text);
    }

    /// The name of the control that has the focus.
    pub fn focused(&mut self) -> String {
        self.harness.step();
        let mut nodes = self.harness.root().children_recursive();
        let node = nodes.find(|node| node.is_focused());
        node.and_then(|node| node.accesskit_node().label())
            .unwrap_or_default()
    }
}
