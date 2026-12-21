#!/usr/bin/env bash
# bin/contracts/loopback_ports.sh
#
# Compose files publish ports on 127.0.0.1 only (#18), so a dev or standalone
# run on a laptop is not reachable from the rest of the network. The one
# exception is the root compose.atlantis.yml: the shared Atlantis host is
# meant to be reached over the LAN.
#
# The file is parsed as YAML (Ruby's Psych, in the standard library) and every
# mapping key equal to "ports" is checked, however it is quoted or spaced and
# in block or flow style. Each entry must be either a short-syntax string
# bound to 127.0.0.1 ("127.0.0.1:3000:3000", "127.0.0.1::8080") or a
# long-syntax mapping with host_ip: 127.0.0.1. Anything else under ports
# (a YAML alias, a scalar, a nested mapping, an entry that is itself an
# alias) fails closed, as does a mapping key that is not a plain string, a
# top-level include, an extends.file (this check reads only the tracked file
# itself, not files it pulls in), a YAML merge key (<<) in an extends mapping
# or at the top level (where it could bring in file or include unseen), and a
# file that does not parse. An alias used as a key is resolved, so a change in
# YAML representation cannot slip a port past the check. The Compose
# !override and !reset tags are read through.

# Prints "<line>: <problem>" for each ports entry in a compose file that is not
# bound to 127.0.0.1, or that uses a form this check does not read.
non_loopback_ports() {
  if ! command -v ruby >/dev/null 2>&1; then
    echo "0: ruby is needed to parse compose files for this check"
    return
  fi
  ruby -ryaml - "$1" <<'RUBY'
    LOOPBACK = /\A127\.0\.0\.1:[^:]*:[^:]+\z/
    HINT = 'use "127.0.0.1:<host>:<container>"'

    def report(node, text)
      puts "#{node.start_line + 1}: #{text}"
    end

    def scalar(node, key)
      return nil unless node.is_a?(Psych::Nodes::Mapping)
      node.children.each_slice(2) do |k, v|
        return v if k.is_a?(Psych::Nodes::Scalar) && k.value == key
      end
      nil
    end

    def check_entry(node)
      case node
      when Psych::Nodes::Scalar
        report(node, "#{node.value} is not bound to 127.0.0.1; #{HINT}") unless node.value.match?(LOOPBACK)
      when Psych::Nodes::Mapping
        host = scalar(node, "host_ip")
        unless host.is_a?(Psych::Nodes::Scalar) && host.value == "127.0.0.1"
          report(node, "long-syntax port without host_ip: 127.0.0.1; #{HINT}")
        end
      else
        report(node, "a ports entry this check does not read (#{node.class.name.split('::').last.downcase}); #{HINT}")
      end
    end

    def check_ports(node)
      case node
      when Psych::Nodes::Sequence
        node.children.each { |entry| check_entry(entry) }
      when Psych::Nodes::Scalar
        # !reset with no value clears the list; any other scalar is not a list.
        return if node.tag == "!reset" && ["", "null", "~"].include?(node.value)
        report(node, "ports: #{node.value} is not a list; #{HINT}")
      else
        report(node, "ports is a #{node.class.name.split('::').last.downcase}, which this check does not read; #{HINT}")
      end
    end

    # Anchors, so an alias used as a key (*pk : [...]) can be resolved.
    ANCHORS = {}
    def collect(node)
      ANCHORS[node.anchor] = node if !node.is_a?(Psych::Nodes::Alias) && node.respond_to?(:anchor) && node.anchor
      (node.children || []).each { |c| collect(c) } if node.respond_to?(:children)
    end

    def resolve(node)
      seen = 0
      while node.is_a?(Psych::Nodes::Alias) && seen < 50
        node = ANCHORS[node.anchor]
        seen += 1
      end
      node
    end

    def key_is?(k, name)
      (r = resolve(k)).is_a?(Psych::Nodes::Scalar) && r.value == name
    end

    # extends: <service> stays in this file and is fine. extends: {file: ...}
    # pulls ports from a file this check does not open. A merge key (<<) could
    # bring in file without spelling it out, so it is refused, not guessed at.
    def check_extends(node)
      target = resolve(node)
      case target
      when Psych::Nodes::Scalar
        nil
      when Psych::Nodes::Mapping
        keys = target.children.each_slice(2).map(&:first)
        if keys.any? { |k| key_is?(k, "<<") }
          report(node, "a YAML merge key (<<) in extends, which this check does not read; write the extends mapping out")
        elsif keys.any? { |k| key_is?(k, "file") }
          report(node, "extends.file brings in another file, which this check does not follow; define the service here")
        end
      else
        report(node, "an extends value this check does not read")
      end
    end

    def walk(node, top = false)
      if node.is_a?(Psych::Nodes::Mapping)
        node.children.each_slice(2) do |k, v|
          key = resolve(k)
          unless key.is_a?(Psych::Nodes::Scalar)
            report(k, "a mapping key that is not a plain string, which this check does not read")
            walk(v)
            next
          end
          if key.value == "ports"
            check_ports(v)
          elsif top && key.value == "include"
            report(k, "include brings in other files, which this check does not follow; list their services here or check them separately")
          elsif top && key.value == "<<"
            report(k, "a top-level YAML merge key (<<), which this check does not read; write the top-level keys out")
          else
            check_extends(v) if key.value == "extends"
            walk(v)
          end
        end
      elsif node.respond_to?(:children) && node.children
        node.children.each { |c| walk(c) }
      end
    end

    begin
      stream = Psych.parse_stream(File.read(ARGV[0]))
      collect(stream)
      stream.children.each { |doc| walk(doc.root, true) }
    rescue Psych::SyntaxError => e
      puts "#{e.line}: does not parse as YAML (#{e.problem})"
    rescue SystemCallError, IOError => e
      puts "0: could not be read (#{e.class.name.split('::').last})"
    end
RUBY
}

# True for the one compose file allowed to publish on every interface.
loopback_exempt() {
  [[ "$1" == "compose.atlantis.yml" || "$1" == "compose.atlantis.yaml" ]]
}

contract_run() {
  : "${ROOT_DIR:?ROOT_DIR must be set}"
  local file problem problems listing checked=0 failed=0
  # List first, so a failed listing fails the check instead of checking nothing.
  if ! listing="$(cd "$ROOT_DIR" && git ls-files -- '*compose*.yml' '*compose*.yaml' 2>&1)"; then
    contract_error "could not list tracked compose files, so none were checked: ${listing:-git ls-files failed}"
    return
  fi
  if [[ -z "$listing" ]]; then
    contract_error "found no tracked compose files, so none were checked"
    return
  fi
  while IFS= read -r file; do
    loopback_exempt "$file" && continue
    checked=$((checked + 1))
    # A parser that fails without saying why still fails the file.
    if ! problems="$(non_loopback_ports "$ROOT_DIR/$file" 2>&1)"; then
      failed=$((failed + 1))
      contract_error "$file: could not be checked: ${problems:-the parser exited non-zero}"
      continue
    fi
    [[ -z "$problems" ]] && continue
    failed=$((failed + 1))
    while IFS= read -r problem; do
      contract_error "$file:$problem"
    done <<<"$problems"
  done <<<"$listing"
  contract_info "$((checked - failed)) of $checked compose files publish on 127.0.0.1 only (compose.atlantis.yml exempt)"
}
