# ruby-kino/kino.rb
# frozen_string_literal: true

bind "0.0.0.0"
port Integer(ENV.fetch("PORT", 3000))
mode :ractor
