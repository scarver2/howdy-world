# ruby-hanami/Dockerfile
FROM ruby:3.4.5-slim AS build

RUN apt-get update \
  && apt-get install -y --no-install-recommends build-essential \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY Gemfile ./
RUN bundle install

FROM ruby:3.4.5-slim

WORKDIR /app

COPY --from=build /usr/local/bundle /usr/local/bundle
COPY --from=build /app/Gemfile.lock ./
COPY . .

RUN useradd --create-home --uid 10001 app \
  && chown -R app:app /app
USER app

EXPOSE 3000

CMD ["bundle", "exec", "puma", "-b", "tcp://0.0.0.0:3000", "config.ru"]
