#!/usr/bin/env bash
# bin/tests/clojure_namespaces.sh

set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
ruby - "$root" <<'RUBY'
require "fileutils"
require "tmpdir"

# (ns name ...), allowing comments and metadata (^:key, ^Tag, ^{...}) before the name.
# It must be the file's first form: only whitespace and ; comments may come before it,
# so an ns inside a string, (comment ...) or a discarded #_ form never counts.
NS = /
  (?<string> "(?:\\.|[^"\\])*" ){0}
  (?<comment> ;[^\n]* ){0}
  (?<map> \{ (?: \g<string> | \g<comment> | \\. | \g<map> | [^{}"\\;] )* \} ){0}
  (?<space> (?: [\s,] | \g<comment> )+ ){0}
  (?<meta> \#?\^ (?: \g<map> | \g<string> | [^\s,(){}\[\]";^]++ ) ){0}
  \A \g<space>? \(ns \g<space> (?: \g<meta> \g<space>? )*+ (?<name> [^\s,(){}\[\]";^]+ )
/mx

def check(root)
  files = Dir.glob("clojure/test/**/*_test.clj", base: root).sort
  return [files, ["No Clojure test files found"]] if files.empty?
  seen = {}
  errors = []
  files.each do |file|
    match = NS.match(File.read(File.join(root, file)))
    namespace = match && match[:name]
    expected = file.delete_prefix("clojure/test/").delete_suffix(".clj").tr("/", ".").tr("_", "-")
    errors << "#{file}: expected #{expected}, found #{namespace || 'no namespace'}" unless namespace == expected
    errors << "#{file}: duplicate namespace #{namespace} (#{seen[namespace]})" if namespace && seen.key?(namespace)
    seen[namespace] = file if namespace
  end
  [files, errors]
end

# Each case gives the source of app/a_test.clj and app/b_test.clj, and the errors expected.
B = "(ns app.b-test)"
MISMATCH = "expected app.a-test, found"
{
  "plain" => ["(ns app.a-test\n  (:require [clojure.test :refer :all]))", B, []],
  "map metadata" => ['(ns ^{:doc "Integration tests"} app.a-test)', B, []],
  "nested map, braces in a string" => ["(ns ^{:doc \"a } \\\" {\"\n  :x {:y 1}} app.a-test)", B, []],
  "keyword, tag and old-style metadata" => ["(ns ^:integration ^String #^{:a 1}\n  app.a-test)", B, []],
  "comment before the name" => ["(ns ; wrong.name\n  app.a-test)", B, []],
  "mismatch behind metadata" => ["(ns ^{:doc \"app.a-test\"} app.other)", B, ["#{MISMATCH} app.other"]],
  "duplicate behind metadata" => ["(ns ^:slow app.b-test)", B, ["#{MISMATCH} app.b-test", "duplicate namespace app.b-test"]],
  "metadata without a name" => ["(ns ^:slow)", B, ["#{MISMATCH} no namespace"]],
  "no namespace" => ["(def x 1)", B, ["#{MISMATCH} no namespace"]],
  "after comments and blank lines" => [";; (ns app.wrong)\n\n  ; two\n(ns app.a-test)", B, []],
  "only in a string" => ["(def doc \"\n(ns app.a-test)\n\")", B, ["#{MISMATCH} no namespace"]],
  "only in a comment form" => ["(comment\n  (ns app.a-test))", B, ["#{MISMATCH} no namespace"]],
  "only in a discarded form" => ["#_\n(ns app.a-test)\n(ns app.other)", B, ["#{MISMATCH} no namespace"]],
  "other ns text after the real one" => ["(ns app.other)\n(comment\n(ns app.a-test))", B, ["#{MISMATCH} app.other"]]
}.each do |label, (a, b, expected)|
  Dir.mktmpdir do |dir|
    FileUtils.mkdir_p("#{dir}/clojure/test/app")
    File.write("#{dir}/clojure/test/app/a_test.clj", a)
    File.write("#{dir}/clojure/test/app/b_test.clj", b)
    errors = check(dir).last
    ok = errors.size == expected.size && errors.zip(expected).all? { |got, want| got.include?(want) }
    abort "Namespace case failed: #{label}: #{errors.inspect}" unless ok
  end
end
abort "Namespace case failed: no test files" if Dir.mktmpdir { |dir| check(dir).last.empty? }

files, errors = check(ARGV.fetch(0))
abort errors.join("\n") unless errors.empty?
puts "#{files.size} Clojure test namespaces are unique and match their paths"
RUBY
