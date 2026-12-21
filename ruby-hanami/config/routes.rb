# ruby-hanami/config/routes.rb

require "hanami/routes"

module HowdyWorld
  class Routes < Hanami::Routes
    root to: "home.show"
  end
end
