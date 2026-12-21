# ruby-roda/Dockerfile
FROM ruby:4.0.1-alpine

WORKDIR /app

# Puma compiles native extensions.
RUN apk add --no-cache build-base

COPY Gemfile ./
RUN bundle install

COPY . .
RUN adduser -D -H -u 10001 app && chown -R app:app /app

ENV PORT=3000

EXPOSE 3000
USER app

CMD ["bundle", "exec", "rackup", "--host", "0.0.0.0", "--port", "3000"]
