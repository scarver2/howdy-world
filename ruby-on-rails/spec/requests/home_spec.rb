# ruby-on-rails/spec/requests/home_spec.rb
# frozen_string_literal: true

require 'rails_helper'

RSpec.describe 'Home', type: :request do
  include Rack::Test::Methods

  def app
    Rails.application
  end

  it 'returns a successful response' do
    get '/'

    expect(last_response.status).to eq(200)
    expect(last_response.content_type).to include('text/html')
    expect(last_response.body).to include('Howdy, World!')
  end

  # The proxy serves this page at /ruby-on-rails/ and removes that prefix, so a
  # link from the site root (/icon.png) would miss the app.
  it 'links only to files that load behind the proxy prefix' do
    get '/'
    links = last_response.body.scan(/<(?:link|script|img)\b[^>]*?\b(?:href|src)="([^"]+)"/).flatten
    expect(links).not_to be_empty

    links.each do |link|
      path = URI.join('http://example.org/ruby-on-rails/', link).path
      expect(path).to start_with('/ruby-on-rails/'), "#{link} is outside the prefix"

      get path.delete_prefix('/ruby-on-rails')
      expect(last_response.status).to eq(200), "#{link} did not load"
    end
  end
end
