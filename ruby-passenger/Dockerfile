# ruby-passenger/Dockerfile
FROM ruby:4.0.10-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libcurl4 libssl-dev libcurl4-openssl-dev && rm -rf /var/lib/apt/lists/*
COPY Gemfile Gemfile.lock ./
RUN bundle config set without "development test" && bundle install
COPY . .
RUN useradd --create-home --uid 10001 app && chown -R app:app /app
USER app
ENV PORT=3000
EXPOSE 3000
CMD ["bin/run"]
