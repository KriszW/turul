//! How the window looks on this computer.

use std::path::{Path, PathBuf};

use eframe::egui;
use egui::{SystemTheme, ThemePreference, ViewportCommand};
use serde::{Deserialize, Serialize};

use crate::icons;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Theme {
    #[default]
    System,
    Light,
    Dark,
}

impl Theme {
    pub const ALL: [(Self, &'static str, char); 3] = [
        (Self::System, "Like this computer", icons::MONITOR),
        (Self::Light, "Light", icons::SUN),
        (Self::Dark, "Dark", icons::MOON),
    ];
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Prefs {
    pub theme: Theme,
    pub zoom: f32,
    pub sidebar: bool,
    /// Keeps what was looked up open below every question.
    pub steps: bool,
    /// Nothing moves.
    pub still: bool,
    /// The size of the window when it was closed last.
    pub size: [f32; 2],
}

impl Default for Prefs {
    fn default() -> Self {
        Self {
            theme: Theme::System,
            zoom: 1.0,
            sidebar: true,
            steps: false,
            still: false,
            size: [1280.0, 820.0],
        }
    }
}

pub const LEAST: [f32; 2] = [400.0, 300.0];
pub const ZOOM: std::ops::RangeInclusive<f32> = 0.7..=2.0;

impl Prefs {
    /// Somebody can have changed the file, so nothing in it is trusted to make sense.
    fn read(text: &str) -> Self {
        let mut prefs: Self = serde_json::from_str(text).unwrap_or_default();
        let usual = Self::default();
        if !ZOOM.contains(&prefs.zoom) {
            prefs.zoom = usual.zoom;
        }
        for ((size, least), usual) in prefs.size.iter_mut().zip(LEAST).zip(usual.size) {
            if !(least..=10_000.0).contains(size) {
                *size = usual;
            }
        }
        prefs
    }

    pub fn apply(&self, ctx: &egui::Context) {
        let (theme, window) = match self.theme {
            Theme::System => (ThemePreference::System, SystemTheme::SystemDefault),
            Theme::Light => (ThemePreference::Light, SystemTheme::Light),
            Theme::Dark => (ThemePreference::Dark, SystemTheme::Dark),
        };
        ctx.set_theme(theme);
        ctx.send_viewport_cmd(ViewportCommand::SetTheme(window));
        ctx.set_zoom_factor(self.zoom);
        let time = if self.still { 0.0 } else { 0.12 };
        ctx.all_styles_mut(|style| style.animation_time = time);
    }
}

/// The file with the preferences. Losing it does not matter, so failures are not told.
pub struct Shelf {
    path: Option<PathBuf>,
    kept: Prefs,
}

impl Shelf {
    pub fn open(path: Option<PathBuf>) -> Self {
        let text = path
            .as_deref()
            .and_then(|path| std::fs::read_to_string(path).ok());
        let kept = Prefs::read(&text.unwrap_or_default());
        Self { path, kept }
    }

    pub fn prefs(&self) -> &Prefs {
        &self.kept
    }

    /// Writes the preferences down, if they have changed.
    pub fn keep(&mut self, prefs: &Prefs) {
        if self.kept == *prefs {
            return;
        }
        self.kept = prefs.clone();
        let directory = self.path.as_deref().and_then(Path::parent);
        if let (Some(path), Some(directory), Ok(text)) =
            (&self.path, directory, serde_json::to_string(prefs))
        {
            let _ = std::fs::create_dir_all(directory);
            let _ = std::fs::write(path, text);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_makes_no_sense_is_replaced() {
        let usual = Prefs::default();
        for text in ["", "{", "[]", r#"{"theme": "pink"}"#, r#"{"zoom": 0}"#] {
            assert_eq!(Prefs::read(text), usual, "{text}");
        }
        let read = Prefs::read(r#"{"zoom": 90, "size": [1, 900], "steps": true, "more": 1}"#);
        assert_eq!(read.zoom, usual.zoom);
        assert_eq!(read.size, [usual.size[0], 900.0]);
        assert!(read.steps && read.sidebar);
    }

    #[test]
    fn preferences_are_there_the_next_time() {
        let name = format!("turul-prefs-{}", uuid::Uuid::new_v4());
        let directory = std::env::temp_dir().join(name);
        let path = directory.join("window.json");
        let mut shelf = Shelf::open(Some(path.clone()));
        shelf.keep(&Prefs::default());
        assert!(!path.exists());
        let prefs = Prefs {
            theme: Theme::Dark,
            zoom: 1.5,
            ..Prefs::default()
        };
        shelf.keep(&prefs);
        assert_eq!(*Shelf::open(Some(path)).prefs(), prefs);
        std::fs::remove_dir_all(directory).expect("it was written");
        let mut nowhere = Shelf::open(None);
        nowhere.keep(&prefs);
        assert_eq!(*nowhere.prefs(), prefs);
    }
}
