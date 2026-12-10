#!/usr/bin/env bash
# Spike B transport stress (host-matrix 6.7). Drives Bitwig's transport through the
# GENESIS Bank Bridge test ops and records MIDI + transport position with transport_probe.py.
set -u
E=${1:-tests/host/evidence/2026-12-10_spikeB_transport}
PY=.venv/Scripts/python; B="$PY tests/host/bridge_query.py"
W() { $PY tests/host/bank_writer.py --log ${E}_writer.jsonl --tcp 127.0.0.1:58017 "$@" > /dev/null 2>&1; }
mark() { echo "$(date +%T.%N | cut -c1-12) $*" >> ${E}_steps.txt; }
rm -f ${E}*
$PY tests/host/transport_probe.py --port "GENESIS Pad" --seconds ${SECONDS_TOTAL:-120} --out ${E}.jsonl > ${E}.txt 2>&1 &
PROBE=$!
sleep 1.5
$B TL=0,0,8 Tj=0 Tp > /dev/null; mark "S0 play from 0"
sleep 2; mark "S0 unpaced 62 gen40"; W --pitch 62 --gen 40; sleep 6
$B Ts > /dev/null; mark "S1 stop; unpaced 64 gen41 while stopped"; sleep 1; W --pitch 64 --gen 41; sleep 3
$B Tj=0 Tp > /dev/null; mark "S1 play"; sleep 7
mark "S2 paced 65 gen42 (7.5 s), stop after 2.5 s, play 2 s later"
( W --pitch 65 --gen 42 --chunk 32 --pause-ms 150 ) & WP=$!; sleep 2.5; $B Ts > /dev/null; sleep 2; $B Tp > /dev/null; wait $WP; sleep 8
mark "S3 paced 66 gen43, seek to beat 40 after 3 s"
( W --pitch 66 --gen 43 --chunk 32 --pause-ms 150 ) & WP=$!; sleep 3; $B Tj=40 > /dev/null; wait $WP; sleep 7
mark "S4 loop beats 48..56 (2 bars) on, paced 67 gen44 across wraps"
$B TL=1,48,8 Tj=48 > /dev/null; ( W --pitch 67 --gen 44 --chunk 32 --pause-ms 150 ); sleep 9
$B TL=0,48,8 > /dev/null
mark "S5 unpaced 69 gen45 then seek to beat 61.5 (mid-bar) right after send"
$B Tj=56 > /dev/null; sleep 1; W --pitch 69 --gen 45; $B Tj=61.5 > /dev/null; sleep 8
$B Ts > /dev/null; mark "end"
wait $PROBE
cat ${E}_steps.txt; cat ${E}.txt
