#!/usr/bin/env bash
# Spike B seek-while-playing stress (host-matrix 6.7), via the bridge's 'TJ' op.
set -u
E=${1:-tests/host/evidence/2026-12-10_spikeB_seek}
PY=.venv/Scripts/python; B="$PY tests/host/bridge_query.py"
W() { $PY tests/host/bank_writer.py --log ${E}_writer.jsonl --tcp 127.0.0.1:58017 "$@" > /dev/null 2>&1; }
mark() { echo "$(date +%T.%N | cut -c1-12) $*" >> ${E}_steps.txt; }
rm -f ${E}*
$PY tests/host/transport_probe.py --port "GENESIS Pad" --seconds 46 --out ${E}.jsonl > ${E}.txt 2>&1 &
PROBE=$!
sleep 1.5
$B TL=0,0,8 Ts > /dev/null; $B TJ=0 > /dev/null; $B Tp > /dev/null; mark "play from 0"; sleep 3
mark "S3 paced 70 gen50, seek to beat 40 after 3 s"
( W --pitch 70 --gen 50 --chunk 32 --pause-ms 150 ) & WP=$!; sleep 3; $B TJ=40 > /dev/null; mark "seek 40"; wait $WP; sleep 8
mark "S5 unpaced 72 gen51 then seek to beat 81.5 (mid-bar) right after"
W --pitch 72 --gen 51; $B TJ=81.5 > /dev/null; mark "seek 81.5"; sleep 8
mark "S6 seek backwards to 8 right after an unpaced 74 gen52"
W --pitch 74 --gen 52; $B TJ=8 > /dev/null; mark "seek 8"; sleep 8
$B Ts > /dev/null; mark "end"
wait $PROBE
cat ${E}_steps.txt; cat ${E}.txt
