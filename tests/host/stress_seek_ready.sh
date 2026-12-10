#!/usr/bin/env bash
# Seek between READY (accept) and the bar line: the swap must follow the new timeline.
set -u
E=${1:-tests/host/evidence/2026-12-10_spikeB_seek_ready}
PY=.venv/Scripts/python; B="$PY tests/host/bridge_query.py"
W() { $PY tests/host/bank_writer.py --log ${E}_writer.jsonl --tcp 127.0.0.1:58017 "$@" > /dev/null 2>&1; }
mark() { echo "$(date +%T.%N | cut -c1-12) $*" >> ${E}_steps.txt; }
rm -f ${E}*
$PY tests/host/transport_probe.py --port "GENESIS Pad" --seconds 40 --out ${E}.jsonl > ${E}.txt 2>&1 &
PROBE=$!
sleep 1.5; $B TJ=0 > /dev/null; $B Tp > /dev/null; mark "play"; sleep 2
for i in 1 2 3; do
  p=$((60 + i)); t=$((4*i + 1)).5
  mark "R$i unpaced $p gen$((60+i)); seek to beat $t ~1.6 s after start"
  ( W --pitch $p --gen $((60+i)) ) & WP=$!; sleep 1.0; $B TJ=$t > /dev/null; mark "seek $t"; wait $WP; sleep 6
done
$B Ts > /dev/null; mark "stop"; sleep 2; mark "end"
wait $PROBE
cat ${E}_steps.txt; cat ${E}.txt
