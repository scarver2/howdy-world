# ruby-kino/Dockerfile
FROM ruby:4.1.0-alpine

WORKDIR /app

RUN apk add --no-cache build-base cargo

COPY Gemfile Gemfile.lock ./
RUN bundle install

COPY . .
RUN adduser -D -H -u 10001 app && chown -R app:app /app

ENV PORT=3000

EXPOSE 3000
USER app

CMD ["bundle", "exec", "kino", "-C", "kino.rb", "config.ru"]
