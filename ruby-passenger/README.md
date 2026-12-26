# Ruby Passenger

A minimal Rack application served by Passenger Standalone.

Install Ruby 4.0.10 and Bundler, then run `bin/setup`, `bin/run` and `bin/test`. The server listens on http://localhost:3000. Use `bin/up` for Docker or visit http://howdy.localhost/ruby-passenger/ through the root proxy.

Passenger can also serve this same Rack application behind NGINX using its native integration mode. See [deployment with NGINX](https://www.phusionpassenger.com/docs/advanced_guides/deployment_and_scaling/nginx/deploy/ruby/) and the [installation tutorial](https://www.phusionpassenger.com/docs/tutorials/deploy_to_production/installations/oss/ownserver/ruby/nginx/).
