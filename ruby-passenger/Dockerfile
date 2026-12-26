# ruby-passenger/Dockerfile
FROM ruby:4.0.10-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends build-essential procps ca-certificates curl libcurl4-openssl-dev libssl-dev libpcre2-dev zlib1g-dev && rm -rf /var/lib/apt/lists/*
RUN gem update --system 4.1.0 --no-document && gem install bundler:4.1.0 --no-document
COPY Gemfile Gemfile.lock ./
RUN bundle config set frozen true && bundle config set without "development test" && bundle install && bundle exec passenger-config install-standalone-runtime --auto
COPY . .
RUN useradd --create-home --uid 10001 app && chown -R app:app /app
USER app
ENV HOST=0.0.0.0 PORT=3000 RACK_ENV=production
EXPOSE 3000
CMD ["bin/run"]
