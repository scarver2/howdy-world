#!/usr/bin/env bash
# bin/tests/clojure_namespaces.sh

set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
ruby - "$root" <<'RUBY'
root = ARGV.fetch(0)
files = Dir.glob("clojure/test/**/*_test.clj", base: root).sort
abort "No Clojure test files found" if files.empty?
seen = {}
errors = []
files.each do |file|
  source = File.read(File.join(root, file))
  namespace = source.match(/^\s*\(ns\s+([^\s()]+)/)&.captures&.first
  expected = file.delete_prefix("clojure/test/").delete_suffix(".clj").tr("/", ".").tr("_", "-")
  errors << "#{file}: expected #{expected}, found #{namespace || 'no namespace'}" unless namespace == expected
  errors << "#{file}: duplicate namespace #{namespace} (#{seen[namespace]})" if namespace && seen.key?(namespace)
  seen[namespace] = file if namespace
end
abort errors.join("\n") unless errors.empty?
puts "#{files.size} Clojure test namespaces are unique and match their paths"
RUBY
