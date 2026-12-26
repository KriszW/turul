//! Pictures for things. They only repeat what the words beside them say.
//!
//! They are painted and never part of a text, so that a screen reader does not try to say
//! them. The font has only these: see `assets/lucide-subset.LICENSE.txt`.

use turul_sdk::models::Tool;

macro_rules! icons {
    ($($name:ident = $code:literal;)*) => {
        $(pub const $name: char = $code;)*
        #[cfg(test)]
        pub const ALL: &[char] = &[$($name),*];
    };
}

icons! {
    BIRD = '\u{e3c5}';
    PLUS = '\u{e13d}';
    SEARCH = '\u{e151}';
    SIDEBAR = '\u{e12a}';
    PANEL = '\u{e431}';
    TALK = '\u{e117}';
    SETTINGS = '\u{e154}';
    LOG_OUT = '\u{e10e}';
    LOG_IN = '\u{e10d}';
    KEY = '\u{e4a3}';
    LINK = '\u{e102}';
    UNLINK = '\u{e19c}';
    SERVER = '\u{e153}';
    DOWN = '\u{e06d}';
    RIGHT = '\u{e06f}';
    LEFT = '\u{e06e}';
    UP = '\u{e070}';
    ARROW_UP = '\u{e04a}';
    ARROW_DOWN = '\u{e042}';
    ARROW_LEFT = '\u{e048}';
    SQUARE = '\u{e167}';
    CLOSE = '\u{e1b2}';
    COPY = '\u{e09e}';
    CHECK = '\u{e06c}';
    REFRESH = '\u{e145}';
    RETRY = '\u{e148}';
    EDIT = '\u{e1f9}';
    EYE = '\u{e0ba}';
    EYE_OFF = '\u{e0bb}';
    FILE_TEXT = '\u{e0cc}';
    FILE_CODE = '\u{e0c3}';
    FOLDER_SEARCH = '\u{e339}';
    PULL_REQUEST = '\u{e0e5}';
    COMMIT = '\u{e0e3}';
    DIFF = '\u{e0e2}';
    TICKET = '\u{e20f}';
    MAIL = '\u{e10f}';
    DATABASE = '\u{e0ad}';
    ACTIVITY = '\u{e038}';
    TABLE = '\u{e2f9}';
    ALERT = '\u{e077}';
    WARNING = '\u{e193}';
    INFO = '\u{e0f9}';
    UNKNOWN = '\u{e082}';
    DONE = '\u{e226}';
    FAILED = '\u{e084}';
    CLOCK = '\u{e087}';
    HISTORY = '\u{e1f5}';
    NETWORK = '\u{e125}';
    ZAP = '\u{e1b4}';
    SPARKLES = '\u{e412}';
    BOOK = '\u{e05f}';
    HAMMER = '\u{e0ec}';
    ROCKET = '\u{e286}';
    REPLY = '\u{e22a}';
    FOLLOWS = '\u{e0a2}';
    SUN = '\u{e178}';
    MOON = '\u{e11e}';
    MONITOR = '\u{e11d}';
    KEYBOARD = '\u{e284}';
    STEPS = '\u{e408}';
    SHIELD = '\u{e1ff}';
    LOCK = '\u{e10b}';
    GAUGE = '\u{e1bf}';
    MORE = '\u{e0b6}';
    LAYERS = '\u{e529}';
    BROWSER = '\u{e0b9}';
    LOOK = '\u{e621}';
    BRAIN = '\u{e3c6}';
}

pub fn tool(tool: Tool) -> char {
    match tool {
        Tool::Search => SEARCH,
        Tool::Open => FILE_TEXT,
        Tool::Files => FOLDER_SEARCH,
        Tool::Related => NETWORK,
        Tool::Impact => ZAP,
        Tool::History => HISTORY,
        Tool::State => ACTIVITY,
        Tool::Rows => TABLE,
    }
}

/// For a kind of thing that was found. The server may know kinds that are not here.
pub fn kind(kind: &str) -> char {
    match kind {
        "file" => FILE_CODE,
        "relationship" => NETWORK,
        "work-item" => TICKET,
        "change" => PULL_REQUEST,
        "commit" => COMMIT,
        "diff" => DIFF,
        "impact" => ZAP,
        "comparison" => LAYERS,
        "rows" => TABLE,
        "files" => FOLDER_SEARCH,
        "mail" => MAIL,
        "document" => BOOK,
        "build" => HAMMER,
        "deployment" | "release" => ROCKET,
        "workload" => ACTIVITY,
        "resource" => SERVER,
        "telemetry" => GAUGE,
        "alert" => ALERT,
        _ => FILE_TEXT,
    }
}
