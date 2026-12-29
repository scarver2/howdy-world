# ruby-falcon/Dockerfile
FROM ruby:4.1.0-alpine

WORKDIR /app

RUN apk add --no-cache \
    build-base \
    openssl-dev \
    pkgconfig

# Retain the existing locked Bundler toolchain for frozen installation
RUN gem update --system 4.1.0 --no-document && \
    gem install bundler:4.1.0 --no-document

COPY Gemfile Gemfile.lock ./

RUN bundle install

COPY . .

RUN adduser -D -H -u 10001 app && chown -R app:app /app
USER app
ENV PORT=3000

EXPOSE 3000

CMD ["falcon", "serve", "--bind", "http://0.0.0.0:3000"]
