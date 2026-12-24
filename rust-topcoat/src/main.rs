// rust-topcoat/src/main.rs
use topcoat::{
    Result,
    context::Cx,
    router::{module_router, page},
    view::{View, view},
};

#[tokio::main]
async fn main() {
    topcoat::start(module_router!().build())
        .await
        .expect("serve Topcoat");
}

#[page]
async fn home(cx: &Cx) -> Result<impl View> {
    Ok(view! {
        <!DOCTYPE html>
        <html>
            <head><title>"Howdy from Rust Topcoat"</title></head>
            <body><h1>"Howdy, World! ð¤ "</h1></body>
        </html>
    })
}
