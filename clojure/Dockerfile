# clojure/Dockerfile

FROM clojure:temurin-21-lein

WORKDIR /app
COPY . .

RUN lein deps
RUN lein uberjar

RUN useradd --system --uid 10001 --no-create-home app && chown -R app:app /app
USER app
EXPOSE 3000

CMD ["java", "-jar", "target/clojure-app-0.1.0-standalone.jar"]
