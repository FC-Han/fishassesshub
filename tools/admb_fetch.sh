#!/usr/bin/env bash
# 分段并行下载 ADMB Windows 发行包。
#
# 为什么不用单连接：实测单个连接稳定在 20-30 KB/s，283 MB 要 2.5 小时；
# 同一时段下 GitHub Release 的小文件（MFCL 11 MB）能跑到 1.6 MB/s，
# 说明限速是按连接而不是按站点。开 6 段并行，每段一个连接，总吞吐抬上去。
#
# 完成后按段序拼接，并核对总字节数与 GitHub API 给的一致 ——
# 少一段就拼不上，宁可报错也不留一个「看起来完整」的半包。
set -uo pipefail

URL="https://github.com/admb-project/admb/releases/download/admb-13.2/admb-13.2-windows.zip"
TOTAL=283282131
OUT_DIR="G:/assess/external/admb_dl"
N=6
OUT="$OUT_DIR/admb-13.2-windows.zip"

mkdir -p "$OUT_DIR"
rm -f "$OUT_DIR"/part_*

CHUNK=$(( (TOTAL + N - 1) / N ))
pids=()
for i in $(seq 0 $((N - 1))); do
  start=$(( i * CHUNK ))
  end=$(( start + CHUNK - 1 ))
  if [ "$end" -ge "$TOTAL" ]; then end=$(( TOTAL - 1 )); fi
  part="$OUT_DIR/part_$(printf '%02d' $i)"
  (
    # -C - 不要：每段是固定 range，续传语义会与之冲突
    for attempt in 1 2 3 4 5; do
      curl -sSL --max-time 3600 -r "${start}-${end}" -o "$part" "$URL" && \
        [ "$(stat -c%s "$part" 2>/dev/null || echo 0)" -eq $((end - start + 1)) ] && exit 0
      echo "part $i attempt $attempt incomplete" >&2
      sleep 3
    done
    exit 1
  ) &
  pids+=($!)
done

fail=0
for p in "${pids[@]}"; do wait "$p" || fail=1; done
if [ "$fail" -ne 0 ]; then echo "FAILED: some parts incomplete" >&2; exit 1; fi

cat "$OUT_DIR"/part_* > "$OUT"
got=$(stat -c%s "$OUT")
echo "assembled bytes=$got expected=$TOTAL"
if [ "$got" -ne "$TOTAL" ]; then echo "SIZE MISMATCH" >&2; exit 2; fi
rm -f "$OUT_DIR"/part_*
echo "OK $OUT"
