//! The window without a screen, driven through what a screen reader sees.

use std::sync::Arc;
use std::time::{Duration, Instant};

use eframe::egui::{
    Event, Key, Modifiers, OutputCommand, PointerButton, Vec2, ViewportCommand, accesskit::Role,
};
use egui_kittest::Harness;
use egui_kittest::kittest::{NodeT, Queryable};
use turul_desktop::{Choice, Desktop, Settings};
use turul_sdk::TokenStore;
use turul_sdk::text::is_hostile;

pub struct Desk {
    pub harness: Harness<'static, Desktop>,
    /// What was copied last.
    pub copied: String,
    /// What the title bar says.
    pub title: String,
    /// Whether the window has asked for the attention of the person.
    pub calls: bool,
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
            .with_size([1280.0, 820.0])
            .build_eframe(|cc| Desktop::new(&cc.egui_ctx, settings));
        Self {
            harness,
            copied: String::new(),
            title: String::new(),
            calls: false,
        }
    }

    /// Draws the window, and takes what it tells the system.
    pub fn step(&mut self) {
        self.harness.step();
        let output = self.harness.output();
        for command in &output.platform_output.commands {
            if let OutputCommand::CopyText(text) = command {
                self.copied.clone_from(text);
            }
        }
        let views = output.viewport_output.values();
        for command in views.flat_map(|view| &view.commands) {
            match command {
                ViewportCommand::Title(title) => self.title.clone_from(title),
                ViewportCommand::RequestUserAttention(_) => self.calls = true,
                _ => {}
            }
        }
    }

    fn steps(&mut self, count: usize) {
        for _ in 0..count {
            self.step();
        }
    }

    pub fn resize(&mut self, width: f32, height: f32) {
        self.harness.set_size(Vec2::new(width, height));
        self.steps(3);
    }

    /// Tells the window whether the person is working in it or in another one.
    pub fn has_focus(&mut self, has_focus: bool) {
        let input = self.harness.input_mut();
        let id = input.viewport_id;
        input.viewports.entry(id).or_default().focused = Some(has_focus);
        input.focused = has_focus;
        self.steps(2);
    }

    /// Everything that is in the window, one piece of text per line.
    pub fn texts(&mut self) -> String {
        self.step();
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
        let rect = node.rect();
        if window.contains_rect(rect) {
            // All at once, because the control may be somewhere else in the next picture.
            let pos = rect.center();
            let button = |pressed| Event::PointerButton {
                pos,
                button: PointerButton::Primary,
                pressed,
                modifiers: Modifiers::NONE,
            };
            let events = [Event::PointerMoved(pos), button(true), button(false)];
            self.harness.input_mut().events.extend(events);
        } else {
            node.click_accesskit();
        }
        self.steps(2);
    }

    /// Clicks on the first control whose name has this in it.
    #[track_caller]
    pub fn click_about(&mut self, text: &str) {
        self.until(text, |texts| texts.contains(text));
        let nodes = self.harness.root().children_recursive();
        let names = nodes.filter_map(|node| {
            let node = node.accesskit_node();
            let is_control = !matches!(node.role(), Role::Label | Role::TextRun);
            node.label()
                .filter(|name| is_control && name.contains(text))
        });
        let name = names.map(|name| name.to_string()).next();
        let name = name.unwrap_or_else(|| panic!("nothing to click on is about {text}"));
        self.click(&name);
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
        // The harness draws once for each event that it is given, and only the last picture
        // can be looked at.
        self.harness.input_mut().modifiers = modifiers;
        for pressed in [true, false] {
            self.harness.input_mut().events.push(Event::Key {
                key,
                physical_key: None,
                pressed,
                repeat: false,
                modifiers,
            });
            self.step();
        }
        self.harness.input_mut().modifiers = Modifiers::NONE;
        self.steps(2);
    }

    /// Types into whatever has the focus.
    pub fn types(&mut self, text: &str) {
        self.harness.event(Event::Text(text.into()));
        self.steps(2);
    }

    /// Goes from control to control until one has a name that starts like this.
    #[track_caller]
    pub fn tab_to(&mut self, start: &str) {
        let mut seen = Vec::new();
        for _ in 0..80 {
            self.press(Key::Tab);
            let name = self.focused();
            if name.starts_with(start) {
                return;
            }
            seen.push(name);
        }
        panic!("{start} cannot be reached from {seen:#?}");
    }

    /// How far a text is from the top of the window, if it is in it.
    pub fn top_of(&self, text: &str) -> Option<f32> {
        let window = self.harness.ctx.content_rect();
        let nodes = self.harness.query_all_by_label(text);
        let rects = nodes.map(|node| node.rect());
        let mut rects = rects.filter(|rect| window.contains(rect.center()));
        Some(rects.next()?.top())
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
        self.steps(2);
        self.press_with(Modifiers::COMMAND, Key::A);
        self.types(text);
    }

    /// The name of the control that has the focus.
    pub fn focused(&mut self) -> String {
        self.step();
        let mut nodes = self.harness.root().children_recursive();
        let node = nodes.find(|node| node.is_focused());
        node.and_then(|node| node.accesskit_node().label())
            .unwrap_or_default()
    }
}
