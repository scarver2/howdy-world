# ruby-passenger/app.rb
# frozen_string_literal: true

WEBPAGE = <<~HTML
  <!doctype html>
  <html>
    <head><meta charset="utf-8"><title>Howdy from Ruby Passenger</title></head>
    <body><h1>Howdy, World!</h1></body>
  </html>
HTML

# Minimal Rack application served by Passenger.
class App
  def call(_env)
    [200, { 'content-type' => 'text/html; charset=utf-8' }, [WEBPAGE]]
  end
end
