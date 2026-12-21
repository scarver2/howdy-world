# ruby-rage/Dockerfile

FROM ruby:4.0.10-slim

RUN apt-get update -qq && \
    apt-get install -y --no-install-recommends \
    build-essential \
    git \
    libyaml-dev \
    pkg-config && \
    rm -rf /var/lib/apt/lists/*

# Pin RubyGems and Bundler to 4.1.0 (ruby:4.0.10 ships 4.0.20 of both)
RUN gem update --system 4.1.0 --no-document && \
    gem install bundler:4.1.0 --no-document

WORKDIR /app

COPY Gemfile* ./

RUN bundle config set deployment 'true' \
    && bundle config set without 'development test' \
    && bundle install

COPY . .

RUN useradd --system --uid 10001 --no-create-home app && chown -R app:app /app
USER app
EXPOSE 3000

ENV RAGE_ENV=production \
    RAGE_PORT=3000 \
    RAGE_BIND=0.0.0.0

CMD ["bundle", "exec", "rage", "s"]
