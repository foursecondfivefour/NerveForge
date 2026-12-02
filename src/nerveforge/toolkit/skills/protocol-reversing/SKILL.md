---
name: protocol-reversing
description: "Turn captured traffic into a message grammar, then into a client that can speak it. Use when working on: network, protocol, pcap."
license: MIT
metadata:
  category: protocol
  tags: network, protocol, pcap
  tools: tshark
  optional-tools: scapy, strings
---

# Protocol reversing

A capture is a recording, not a specification. The job is to turn it into a
grammar and then into a client that can talk.

## Order of steps

1. **Get a second capture before decoding the first.** One session cannot show
   you which bytes are fixed and which are data. Two sessions of the *same*
   action, with one thing changed between them, can.
2. **Start at the transport, not the payload.** Ports, TLS, length prefixes.
   If it is TLS and you are authorised, note that and say where a key would
   come from; if it is not, `tshark -d tcp.port==NNNN,foo` gives you a stream
   you can follow by eye.
3. **Find the framing.** Every protocol answers "where does this message end".
   Length field, delimiter, TCP segment, or nothing at all. Everything else is
   easier once you know.
4. **Diff two requests that differ in one field.** Human memory is bad at hex;
   a diff is good at it. This is the single highest-value step.
5. **Guess the encoding of each field separately.** Integers big/little endian,
   timestamps as epoch or tick count, ids as random or sequential, strings as
   UTF-8/UTF-16/null-padded.
6. **Write the parser, then the generator.** A `scapy` layer that can both
   dissect and build is the compact way to prove you understand the format:
   if you can re-encode a captured message byte for byte, the grammar is right.

## What people get wrong

- Believing a checksum is encryption. If flipping a byte makes the field change
  predictably, it is a checksum.
- Ignoring compression. The "random 40 bytes" in the middle is often zlib or
  brotli, and `strings` on the decompressed payload answers half the questions.
- Reversing the protocol when the client is easier to read. If there is a
  binary client, `binary-triage` may get you there faster.

## Definition of done

A message can be described field by field, a captured request can be
reconstructed exactly, and you can name the checksum, the framing and the
encoding of every field. A crafted request gets a sensible reply.

## With the tools here

`tshark` for reading and extracting fields from captures, `scapy` for the
parser/generator. When the endpoint is HTTP with signed requests, capture the
signing function once and the rest is `dynamic-tracing`.
