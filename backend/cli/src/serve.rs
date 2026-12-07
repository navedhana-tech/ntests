//! `ntests serve`: the same commands as the desktop app, over HTTP on 127.0.0.1, so the app's screens can run in a
//! browser during development, and other tools can drive ntests.
//!
//! POST /api/<command> with the arguments as JSON answers `{"ok": value}` or `{"error": {code, message}}`.
//! GET /api/events streams run updates as server-sent events.
//!
//! Every request must carry the token printed at start (`X-Ntests: <token>`, or `?token=<token>` for the event stream,
//! which a browser's EventSource can't add headers to), so other programs on this machine can't drive it. Browsers
//! must also come from an allowed origin: the custom header forces a preflight, refused for any other origin.

use ntests_core::api;
use ntests_core::runner::{Listener, Update};
use std::io::Write;
use std::sync::{Arc, Mutex, mpsc};
use tiny_http::{Header, Method, Request, Response, Server};

type Subscribers = Arc<Mutex<Vec<mpsc::Sender<String>>>>;

/// Streams run updates straight to the socket, flushed one by one: a response body would be buffered until 8 KB.
fn stream_events(request: Request, headers: Vec<Header>, receiver: mpsc::Receiver<String>) {
    let mut head = String::from("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache\r\nConnection: keep-alive\r\n");
    for h in headers {
        head.push_str(&format!("{}: {}\r\n", h.field, h.value));
    }
    head.push_str("\r\n");
    let mut socket = request.into_writer();
    if socket.write_all(head.as_bytes()).and_then(|_| socket.flush()).is_err() {
        return;
    }
    loop {
        // A comment every 15 seconds keeps the connection open and finds a closed one
        let chunk = match receiver.recv_timeout(std::time::Duration::from_secs(15)) {
            Ok(message) => format!("data: {message}\n\n"),
            Err(mpsc::RecvTimeoutError::Timeout) => ": keep-alive\n\n".into(),
            Err(mpsc::RecvTimeoutError::Disconnected) => return,
        };
        if socket.write_all(chunk.as_bytes()).and_then(|_| socket.flush()).is_err() {
            return;
        }
    }
}

fn header(name: &str, value: &str) -> Header {
    Header::from_bytes(name.as_bytes(), value.as_bytes()).unwrap()
}

fn origin_of(request: &Request) -> Option<String> {
    request.headers().iter().find(|h| h.field.equiv("Origin")).map(|h| h.value.to_string())
}

fn cors(origin: &Option<String>, allowed: &[String]) -> Vec<Header> {
    match origin {
        Some(o) if allowed.contains(o) => vec![
            header("Access-Control-Allow-Origin", o),
            header("Access-Control-Allow-Headers", "Content-Type, X-Ntests"),
            header("Access-Control-Allow-Methods", "GET, POST"),
            header("Vary", "Origin"),
        ],
        _ => vec![],
    }
}

fn respond(request: Request, status: u16, body: String, headers: Vec<Header>) {
    let mut response = Response::from_string(body).with_status_code(status).with_header(header("Content-Type", "application/json"));
    for h in headers {
        response.add_header(h);
    }
    let _ = request.respond(response);
}

/// 32 random hex characters from the operating system.
fn new_token() -> std::io::Result<String> {
    let mut bytes = [0u8; 16];
    getrandom::getrandom(&mut bytes).map_err(|e| std::io::Error::other(e.to_string()))?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

/// Compares without stopping at the first difference, so timing doesn't reveal the token.
fn same(a: &str, b: &str) -> bool {
    a.len() == b.len() && a.bytes().zip(b.bytes()).fold(0, |d, (x, y)| d | (x ^ y)) == 0
}

fn carries_token(request: &Request, token: &str) -> bool {
    let in_header = request.headers().iter().any(|h| h.field.equiv("X-Ntests") && same(h.value.as_str(), token));
    let in_query = request.url().split_once('?').is_some_and(|(_, q)| q.split('&').any(|kv| kv.strip_prefix("token=").is_some_and(|t| same(t, token))));
    in_header || in_query
}

fn handle(mut request: Request, allowed: Arc<Vec<String>>, token: Arc<String>, subscribers: Subscribers) {
    let origin = origin_of(&request);
    let headers = cors(&origin, &allowed);
    if origin.is_some() && headers.is_empty() {
        return respond(request, 403, r#"{"error":{"code":"forbidden","message":"Origin not allowed"}}"#.into(), vec![]);
    }
    if request.method() == &Method::Options {
        return respond(request, 204, String::new(), headers);
    }
    if !carries_token(&request, &token) {
        return respond(request, 401, r#"{"error":{"code":"unauthorized","message":"Send the token ntests serve printed, as X-Ntests: <token>"}}"#.into(), headers);
    }
    let path = request.url().split('?').next().unwrap_or("").to_string();
    if request.method() == &Method::Get && path == "/api/events" {
        let (sender, receiver) = mpsc::channel();
        subscribers.lock().unwrap().push(sender);
        return stream_events(request, headers, receiver);
    }
    let Some(command) = path.strip_prefix("/api/").filter(|_| request.method() == &Method::Post) else {
        return respond(request, 404, r#"{"error":{"code":"not_found","message":"POST /api/<command>"}}"#.into(), headers);
    };
    let command = command.to_string();
    let mut body = String::new();
    let _ = request.as_reader().read_to_string(&mut body);
    let args = serde_json::from_str(if body.trim().is_empty() { "{}" } else { &body }).unwrap_or(serde_json::json!({}));
    let fan_out = subscribers.clone();
    let listener: Listener = Arc::new(move |update: Update| {
        let text = serde_json::to_string(&update).unwrap_or_default();
        fan_out.lock().unwrap().retain(|s| s.send(text.clone()).is_ok());
    });
    let (status, out) = match api::dispatch(&command, args, listener) {
        Ok(value) => (200, serde_json::json!({ "ok": value })),
        Err(e) => (if e.code == "not_found" { 404 } else { 400 }, serde_json::json!({ "error": e })),
    };
    respond(request, status, out.to_string(), headers);
}

pub fn serve(port: u16, allowed: Vec<String>, token: Option<String>) -> std::io::Result<()> {
    let token = match token.filter(|t| !t.is_empty()) {
        Some(t) => t,
        None => new_token()?,
    };
    let server = Server::http(("127.0.0.1", port)).map_err(std::io::Error::other)?;
    println!("ntests is serving on http://127.0.0.1:{port}/api, for {}", if allowed.is_empty() { "tools without a browser".into() } else { allowed.join(", ") });
    println!("Token: {token}  (send it as X-Ntests: <token>)");
    for origin in &allowed {
        println!("Open {origin}/?ntests_token={token}");
    }
    let (allowed, token) = (Arc::new(allowed), Arc::new(token));
    let subscribers: Subscribers = Arc::new(Mutex::new(vec![]));
    // ponytail: the desktop app runs a scheduler too; with both open a plan could start twice in one 30 s window
    let fan_out = subscribers.clone();
    ntests_core::plans::run_scheduler(
        ntests_core::paths::app_db(),
        Arc::new(move |update: Update| {
            let text = serde_json::to_string(&update).unwrap_or_default();
            fan_out.lock().unwrap().retain(|s| s.send(text.clone()).is_ok());
        }),
    );
    for request in server.incoming_requests() {
        let (allowed, token, subscribers) = (allowed.clone(), token.clone(), subscribers.clone());
        std::thread::spawn(move || handle(request, allowed, token, subscribers));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tokens_are_random_and_compared_whole() {
        let (a, b) = (new_token().unwrap(), new_token().unwrap());
        assert_eq!(a.len(), 32);
        assert_ne!(a, b);
        assert!(same(&a, &a.clone()));
        assert!(!same(&a, &b));
        assert!(!same(&a, &a[..31]));
        assert!(!same(&a, ""));
    }
}
