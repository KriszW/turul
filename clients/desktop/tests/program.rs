//! The program itself, without its window.

use std::process::Command;

fn program() -> Command {
    Command::new(env!("CARGO_BIN_EXE_turul-desktop"))
}

#[test]
fn a_wrong_option_is_a_usage_error() {
    let ran = program().arg("--serve").output().unwrap();
    assert_eq!(ran.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&ran.stderr).contains("--server"));
}

#[cfg(target_os = "linux")]
#[test]
fn without_a_display_it_says_so_and_ends() {
    let mut program = program();
    for name in ["DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET"] {
        program.env_remove(name);
    }
    let ran = program.output().unwrap();
    assert_eq!(ran.status.code(), Some(1));
    let error = String::from_utf8_lossy(&ran.stderr);
    assert!(error.contains("cannot open a window"), "{error}");
}
