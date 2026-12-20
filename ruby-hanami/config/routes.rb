# ruby-hanami/config/routes.rb
module HowdyWorld
  class Routes < Hanami::Routes
    root to: "home.show"
  end
end
