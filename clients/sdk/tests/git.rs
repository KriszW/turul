//! Uncommitted work, read from real repositories.

use std::path::Path;
use std::process::Command;

use turul_sdk::Kind;
use turul_sdk::git::{Change, Uncommitted};
use turul_sdk::requests::{MAX_PENDING_TEXT, NewReview, NewSelection};
use turul_testkit::{Repository, Scratch};

/// What is sent: `path=text`, or `path` for a deletion.
fn sent(work: &Uncommitted) -> Vec<String> {
    let files = work.pending().into_iter();
    files
        .map(|file| match file.text {
            Some(text) => format!("{}={text}", file.path),
            None => file.path,
        })
        .collect()
}

fn read(repository: &Repository) -> Uncommitted {
    Uncommitted::read(repository.path(), None).unwrap()
}

const LONG: &str = "one\ntwo\nthree\nfour\nfive\nsix\nseven\neight\n";

#[test]
fn every_kind_of_change_is_sent() {
    let repository = Repository::new(&[
        ("changed.txt", "old\n"),
        ("staged.txt", "old\n"),
        ("gone.txt", "bye\n"),
        ("old/name.txt", LONG),
        ("same.txt", "same\n"),
        (".gitignore", "*.log\n"),
    ]);
    repository.write("changed.txt", "new\n");
    repository.write("staged.txt", "new\n");
    repository.write("staged new.txt", "added\n");
    repository.git(&["add", "staged.txt", "staged new.txt"]);
    repository.write("dir/új.txt", "untracked\n");
    repository.write("noise.log", "ignored\n");
    repository.git(&["mv", "old/name.txt", "new name.txt"]);
    repository.remove("gone.txt");

    let index = repository.path().join(".git/index");
    let before = std::fs::read(&index).unwrap();
    let work = Uncommitted::read(&repository.path().join("dir"), None).unwrap();
    assert_eq!(std::fs::read(&index).unwrap(), before, "nothing is written");
    assert_eq!(work.start, repository.git(&["rev-parse", "HEAD"]));
    assert_eq!(work.skipped, []);
    let kinds: Vec<_> = work.files.iter().map(|file| format!("{file:?}")).collect();
    assert_eq!(
        kinds,
        [
            "modified changed.txt",
            "added dir/új.txt",
            "deleted gone.txt",
            "renamed new name.txt",
            "added staged new.txt",
            "modified staged.txt",
        ]
    );
    let renamed = format!("new name.txt={LONG}");
    assert_eq!(
        sent(&work),
        [
            "changed.txt=new\n",
            "dir/új.txt=untracked\n",
            "gone.txt",
            "old/name.txt",
            renamed.as_str(),
            "staged new.txt=added\n",
            "staged.txt=new\n",
        ]
    );
}

#[test]
fn what_cannot_be_sent_is_named_with_a_reason() {
    let repository = Repository::new(&[("a.txt", "a\n")]);
    repository.write("a.txt", [0xff, 0xfe, b'a']);
    repository.write("icon.png", b"\x89PNG\0\0");
    repository.write("huge.txt", "x".repeat(MAX_PENDING_TEXT + 1));
    repository.write("nested/file.txt", "inside\n");
    let nested = Repository::inside(repository.path().join("nested"));
    nested.commit();
    let work = read(&repository);
    let skipped: Vec<_> = work
        .skipped
        .iter()
        .map(|skipped| format!("{}: {}", skipped.path, skipped.reason))
        .collect();
    assert_eq!(
        skipped,
        [
            "a.txt: not UTF-8 text",
            "huge.txt: too large: 1000001 bytes, at most 1000000 can be sent",
            "icon.png: a binary file",
            "nested: another Git repository",
        ]
    );
    assert!(work.is_empty());
    let mut review = NewReview::new("backend", NewSelection::default());
    let error = work.add_to(&mut review).unwrap_err();
    assert_eq!(error.kind, Kind::Invalid);
    assert!(error.message.contains("none of the uncommitted files"));
}

#[cfg(unix)]
#[test]
fn links_and_strange_names_are_not_followed_or_sent() {
    use std::os::unix::ffi::OsStrExt;
    let repository = Repository::new(&[("a.txt", "a\n")]);
    let directory = repository.path();
    std::os::unix::fs::symlink("/etc/hostname", directory.join("link")).unwrap();
    std::fs::write(directory.join("back\\slash"), "x").unwrap();
    std::fs::write(directory.join("esc\u{1b}[2J"), "x").unwrap();
    let odd = std::ffi::OsStr::from_bytes(b"odd\xff");
    std::fs::write(directory.join(odd), "x").unwrap();
    let work = read(&repository);
    assert_eq!(work.skipped.len(), 3, "{:?}", work.skipped);
    assert_eq!(sent(&work), ["esc\u{1b}[2J=x"], "a path is sent as it is");
    assert!(
        !format!("{work:?}").contains('\u{1b}'),
        "and shown harmless"
    );
}

#[test]
fn a_rename_survives_what_happens_to_the_old_path() {
    let twice = LONG.repeat(2);
    let repository = Repository::new(&[("a.txt", LONG), ("b.txt", &twice)]);
    repository.git(&["mv", "a.txt", "moved.txt"]);
    repository.write("a.txt", "a new file\n");
    repository.git(&["mv", "b.txt", "binary.txt"]);
    repository.write("binary.txt", format!("\0{twice}"));
    let work = read(&repository);
    let moved = format!("moved.txt={LONG}");
    assert_eq!(sent(&work), ["a.txt=a new file\n", "b.txt", &moved]);
    assert_eq!(work.skipped.len(), 1);
    let mut review = NewReview::new("backend", NewSelection::change(1));
    work.add_to(&mut review).unwrap();
    assert_eq!(review.selection, NewSelection::change(1));
}

#[test]
fn a_file_taken_out_of_the_index_only_is_no_deletion() {
    let repository = Repository::new(&[("a.txt", "old\n")]);
    repository.git(&["rm", "--quiet", "--cached", "a.txt"]);
    repository.write("a.txt", "new\n");
    let work = read(&repository);
    assert_eq!(work.files[0].change, Change::Modified);
    assert_eq!(sent(&work), ["a.txt=new\n"]);
}

#[test]
fn line_endings_are_sent_as_git_stores_them() {
    let repository = Repository::new(&[
        ("auto.txt", "a\n"),
        ("kept.txt", "a\r\n"),
        ("plain.txt", "a\n"),
        ("raw.bat", "a\r\n"),
        (".gitattributes", "auto.txt text=auto\n*.bat -text\n"),
    ]);
    for path in ["auto.txt", "kept.txt", "plain.txt", "raw.bat", "new.txt"] {
        repository.write(path, "b\r\n");
    }
    let as_they_are = [
        "auto.txt=b\n",
        "kept.txt=b\r\n",
        "new.txt=b\r\n",
        "plain.txt=b\r\n",
        "raw.bat=b\r\n",
    ];
    assert_eq!(sent(&read(&repository)), as_they_are);
    repository.git(&["config", "core.autocrlf", "true"]);
    let converted = [
        "auto.txt=b\n",
        "kept.txt=b\r\n",
        "new.txt=b\n",
        "plain.txt=b\n",
        "raw.bat=b\r\n",
    ];
    assert_eq!(sent(&read(&repository)), converted);
}

#[test]
fn commits_that_no_remote_has_are_part_of_the_work() {
    let repository = Repository::new(&[("a.txt", "a\n")]);
    let shared = repository.git(&["rev-parse", "HEAD"]);
    repository.git(&["update-ref", "refs/remotes/origin/main", "HEAD"]);
    let clean = read(&repository);
    assert_eq!((clean.unpushed, clean.is_empty()), (0, true));
    let error = clean
        .add_to(&mut NewReview::new("backend", NewSelection::default()))
        .unwrap_err();
    assert!(error.message.contains("no uncommitted work"), "{error}");

    repository.write("b.txt", "committed here only\n");
    repository.commit();
    repository.write("c.txt", "not committed\n");
    repository.commit();
    repository.write("c.txt", "changed again\n");
    let work = read(&repository);
    assert_eq!((work.start.as_str(), work.unpushed), (shared.as_str(), 2));
    assert_eq!(
        sent(&work),
        ["b.txt=committed here only\n", "c.txt=changed again\n"]
    );
    let mut review = NewReview::new("backend", NewSelection::default());
    work.add_to(&mut review).unwrap();
    assert_eq!(review.selection, NewSelection::between(&shared, &shared));
    review.selection = NewSelection {
        base: Some("release".into()),
        ..NewSelection::default()
    };
    work.add_to(&mut review).unwrap();
    assert_eq!(review.selection, NewSelection::between("release", &shared));

    let work = Uncommitted::read(repository.path(), Some("HEAD")).unwrap();
    assert_eq!(sent(&work), ["c.txt=changed again\n"]);

    repository.git(&["checkout", "--quiet", "--orphan", "fresh"]);
    repository.commit();
    let error = Uncommitted::read(repository.path(), None).unwrap_err();
    assert!(
        error.message.contains("no commit of this branch"),
        "{error}"
    );
}

#[test]
fn an_unfinished_merge_is_refused() {
    let repository = Repository::new(&[("a.txt", "a\n")]);
    repository.git(&["checkout", "--quiet", "-b", "other"]);
    repository.write("a.txt", "theirs\n");
    repository.commit();
    repository.git(&["checkout", "--quiet", "main"]);
    repository.write("a.txt", "ours\n");
    repository.commit();
    let merge = Command::new("git")
        .args(["merge", "other"])
        .current_dir(repository.path())
        .output()
        .unwrap();
    assert!(!merge.status.success());
    let error = Uncommitted::read(repository.path(), None).unwrap_err();
    assert_eq!(error.message, *"a.txt has unresolved merge conflicts");
}

#[test]
fn places_without_work_are_explained() {
    fn refused(path: &Path, head: Option<&str>) -> String {
        Uncommitted::read(path, head).unwrap_err().to_string()
    }
    let empty = Scratch::new("git");
    let path = empty.path();
    let missing = refused(&path.join("missing"), None);
    assert!(missing.contains("is not a directory"), "{missing}");
    let repository = Repository::inside(path.to_owned());
    assert!(refused(path, None).contains("has no commit yet"));
    assert!(refused(path, Some("--output=x")).contains("not a revision"));
    assert!(refused(path, Some("nowhere")).contains("has no commit nowhere"));
    repository.git(&["config", "core.bare", "true"]);
    assert!(
        refused(path, None).contains("bare"),
        "{}",
        refused(path, None)
    );
    let root = path.ancestors().last().unwrap();
    assert!(refused(root, None).contains("is not in a Git repository"));
}
