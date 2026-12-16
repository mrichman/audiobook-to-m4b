# Security policy

## Reporting a vulnerability

Please report security problems privately, through GitHub's
[private vulnerability reporting](https://github.com/mrichman/audiobook-to-m4b/security/advisories/new),
not in a public issue. Include what an attacker could do, and the steps or
files that show it.

You'll get an answer within a week. Once a fix is released, the advisory is
published and credits you unless you'd rather it didn't.

## Supported versions

Fixes go into the latest release only.

## What's in scope

The program reads audio files, folder names, Audible and Audiobookshelf
responses, and Project Gutenberg's catalog, and runs FFmpeg and Whisper on
your files. Problems such as a crafted file or server response that makes it
run commands, write outside the folders it was given, or leak the
Audiobookshelf token are in scope. Bugs in FFmpeg or Whisper themselves belong
with those projects.

## Verifying a release

Every release's wheel, sdist and images carry signed build attestations; the
README's "Check where a release came from" section shows how to verify them.
