#!/usr/bin/env bash
# bin/tests/proxy_redirect.sh
# Offline contract for the python-fastapi proxy_redirect rules: redirects to this
# host go back under /python-fastapi/; redirects to other origins are untouched.
# Reads the rules from the real config and applies nginx's semantics (first
# match wins; plain rules are prefixes with $host expanded, ~ rules are regexes).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
CONF="$ROOT_DIR/_infrastructure/proxy/nginx/conf.d/python-fastapi.conf"

# No rule may match any authority: that would rewrite external redirects.
if grep -n 'proxy_redirect' "$ROOT_DIR"/_infrastructure/proxy/nginx/nginx.conf \
     "$ROOT_DIR"/_infrastructure/proxy/nginx/conf.d/*.conf | grep -F '[^/]'; then
  echo 'proxy_redirect rule matches any host' >&2
  exit 1
fi

perl -e '
  use strict; use warnings;
  my ($conf) = @ARGV;
  my $host = "atlantis.local";
  open my $fh, "<", $conf or die "$conf: $!";
  my @rules;
  while (<$fh>) {
    next unless /^\s*proxy_redirect\s+(\S+)\s+(\S+);/;
    push @rules, [$1, $2];
  }
  die "no proxy_redirect rules in $conf\n" unless @rules;
  sub apply {
    my ($loc) = @_;
    for my $r (@rules) {
      my ($from, $to) = @$r;
      if ($from =~ s/^~//) {
        if (my @m = ($loc =~ /$from/)) {
          (my $out = $to) =~ s/\$(\d)/$m[$1 - 1]/g;
          return $out;
        }
      } else {
        $from =~ s/\$host/$host/g;
        return $to . substr($loc, length $from) if index($loc, $from) == 0;
      }
    }
    return $loc;
  }
  my @cases = (
    ["http://$host/docs",                    "/python-fastapi/docs"],
    ["https://$host/docs?x=1",               "/python-fastapi/docs?x=1"],
    ["http://$host/python-fastapi/docs",     "/python-fastapi/docs"],
    ["/docs",                                "/python-fastapi/docs"],
    ["/python-fastapi/docs",                 "/python-fastapi/docs"],
    ["/python-fastapi",                      "/python-fastapi"],
    ["https://evil.example/x",               "https://evil.example/x"],
    ["http://evil.example/python-fastapi/x", "http://evil.example/python-fastapi/x"],
    ["http://$host.evil.example/x",          "http://$host.evil.example/x"],
    ["//evil.example/x",                     "//evil.example/x"],
  );
  my $fail = 0;
  for my $c (@cases) {
    my $got = apply($c->[0]);
    next if $got eq $c->[1];
    print STDERR "proxy_redirect $c->[0]: got $got, want $c->[1]\n";
    $fail = 1;
  }
  exit $fail;
' "$CONF"

printf 'python-fastapi proxy_redirect contract passed\n'
