use std::{
    io::{BufRead, BufReader, Read, Write},
    net::TcpListener,
    thread,
};

use serde_json::{Value, json};
use turul_sdk::{Api, Error, NewReview, Server};

fn mock(status: u16, response: Value) -> (Api, thread::JoinHandle<(String, String)>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let server = Server::new(&format!(
        "http://{}/prefix/",
        listener.local_addr().unwrap()
    ))
    .unwrap();
    let request = thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        let mut reader = BufReader::new(&stream);
        let mut headers = String::new();
        while !headers.ends_with("\r\n\r\n") {
            assert_ne!(reader.read_line(&mut headers).unwrap(), 0);
        }
        let lower = headers.to_ascii_lowercase();
        let len = lower
            .lines()
            .find_map(|s| s.strip_prefix("content-length: "))
            .map_or(0, |s| s.parse().unwrap());
        let mut body = vec![0; len];
        reader.read_exact(&mut body).unwrap();
        write!(
            stream,
            "HTTP/1.1 {status} Mock\r\nLocation: /elsewhere\r\nConnection: close\r\n\r\n{response}"
        )
        .unwrap();
        assert!(lower.contains("\r\nauthorization: bearer test-token\r\n"));
        (headers, String::from_utf8(body).unwrap())
    });
    (server.with_token("test-token").unwrap(), request)
}

#[test]
fn restricts_credentials_to_secure_urls_and_loopback() {
    for url in [
        "http://localhost:5000",
        "http://127.0.0.2",
        "http://[::1]",
        "https://example.org",
    ] {
        assert!(Server::new(url).is_ok());
    }
    for url in [
        "http://localhost.example.org",
        "http://10.0.0.1",
        "https://user@host",
        "https://host/?x",
        "ftp://localhost",
    ] {
        assert!(matches!(Server::new(url), Err(Error::InvalidUrl)));
    }
    let server = Server::new("https://example.org").unwrap();
    assert!(matches!(
        server.with_token("a\r\nb"),
        Err(Error::InvalidToken)
    ));
}

#[test]
fn submits_authenticated_review_with_defaults() {
    let (api, request) = mock(202, json!({"id":"job1", "status":"queued"}));
    assert_eq!(api.submit(&NewReview::default()).unwrap().id, "job1");
    let (headers, body) = request.join().unwrap();
    assert!(headers.starts_with("POST /prefix/v1/reviews HTTP/1.1"));
    assert_eq!(
        serde_json::from_str::<Value>(&body).unwrap(),
        json!({"profile":"default", "base":"HEAD~1", "head":"HEAD"})
    );
}

#[test]
fn encodes_review_id_and_query_separately() {
    let (api, request) = mock(200, json!([{"name": "foo"}]));
    let hits = api.search("a/b?", "foo & bar").unwrap();
    assert_eq!(hits[0]["name"], "foo");
    let (headers, _) = request.join().unwrap();
    assert!(headers.starts_with("GET /prefix/v1/search/a%2Fb%3F?q=foo+%26+bar HTTP/1.1"));
}

#[test]
fn refuses_redirects() {
    let (api, request) = mock(302, json!({}));
    assert!(matches!(api.me(), Err(Error::Http(status)) if status.as_u16() == 302));
    request.join().unwrap();
}

#[test]
fn loads_typed_profiles_and_an_annotated_diff() {
    let (api, request) = mock(
        200,
        json!([{
            "name":"dev","primary":"shop","kind":"local-git","related":["orders"],
            "context":[],"reviewers":[],"verifier":null
        }]),
    );
    assert_eq!(api.profiles().unwrap()[0].related, ["orders"]);
    assert!(
        request
            .join()
            .unwrap()
            .0
            .starts_with("GET /prefix/v1/profiles ")
    );
    let (api, request) = mock(
        200,
        json!({
            "files":["app/a","app/b"],"selected":1,"omitted":null,
            "rows":[{"kind":"delete","base":1,"head":null,"left":"old","right":"","findings":[0]}]
        }),
    );
    let diff = api.diff("job", 1).unwrap();
    assert_eq!(diff.rows[0].findings, [0]);
    assert!(diff.rows[0].head.is_none());
    assert!(
        request
            .join()
            .unwrap()
            .0
            .starts_with("GET /prefix/v1/diff/job?file=1 ")
    );
}
