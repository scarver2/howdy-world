![Howdy World](https://raw.githubusercontent.com/scarver2/howdy-world/master/_dashboard/www/assets/howdy-world.png)

# Howdy World

Howdy World is a web server demonstration of many software languages and frameworks. It uses NGINX as a reverse-proxy and Docker for deployment. It's _Hello World_ Texas-style!

## Usage

From the root of this repository, launch the Dockerized containers, then visit http://localhost.

```bash
bin/up
open http://howdy.localhost
```
The page will open with a list of endpoints of the currently supported languages, each clickable to demonstrate NGINX' reverse proxy functionality.

### Supported Servers, Languages and Frameworks.

* [.NET](./dotnet)
    * [ASP.NET](./dotnet-aspnet)
* [Caddy](./caddy)
* [Clojure](./clojure)
* Crystal
    * [Crystal Kemal](crystal-kemal)
* Elixir
    * [Bandit](./elixir-bandit)
    * [Phoenix](./elixir-phoenix)
* [Go](./go)
* Java
    * [Spring Boot](./java-spring-boot)
* [JavaScript](./javascript)
    * [Inertia](./javascript-inertia)
    * [jQuery](./javascript-jquery)
    * [React](./javascript-react)
    * [Stimulus](./javascript-stimulus)
    * [Vue](./javascript-vue)
* [NGINX](./nginx) (static HTML file)
* [Odin](./odin)
    * [Odin HTTP](./odin-http) (not working)
* [PHP](./php)
* [Python](./python)
    * [FastAPI](./python-fastapi)
* Ruby
    * [Falcon](./ruby-falcon)
    * [Hanami](./ruby-hanami)
    * [Rage](./ruby-rage)
    * [Ruby on Rails](./ruby-on-rails)
    * [Sinatra](./ruby-sinatra)
    * [WEBrick](./ruby-webrick)
* [Rust](./rust)
    * [Leptos](./rust-leptos)
* [Zig](./zig)

&copy;2026 [Stan Carver II](http://stancarver.com)

![Made in Texas](https://raw.githubusercontent.com/scarver2/howdy-world/master/_dashboard/www/assets/made-in-texas.png)
