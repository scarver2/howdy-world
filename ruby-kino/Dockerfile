# ruby-kino/Dockerfile
FROM ruby:4.1.0-alpine

WORKDIR /app

RUN apk add --no-cache build-base cargo clang21-libclang

ENV BUNDLE_VERSION=4.1.4 \
    BUNDLE_FROZEN=true

COPY Gemfile Gemfile.lock ./
RUN LIBCLANG_PATH=/usr/lib/llvm21/lib bundle install

COPY . .
RUN adduser -D -H -u 10001 app && chown -R app:app /app

ENV PORT=3000

EXPOSE 3000
USER app

CMD ["bundle", "exec", "kino", "-C", "kino.rb", "config.ru"]
