#!/bin/sh
# Download audio-only samples of each VOD: opening 12 min, 3 x 8 min at 25/50/75 %, last 8 min.
set -e
for url in "$@"; do
  id=$(echo "$url" | sed 's#.*/##')
  dur=$(yt-dlp --skip-download --print duration "$url")
  dur=${dur%.*}
  q1=$((dur / 4)); q2=$((dur / 2)); q3=$((dur * 3 / 4)); end=$((dur - 480))
  sec() { printf '%d:%02d:%02d' $(($1 / 3600)) $(($1 % 3600 / 60)) $(($1 % 60)); }
  for range in "0:00:00-0:12:00:a_inicio" \
               "$(sec $q1)-$(sec $((q1 + 480))):b_25" \
               "$(sec $q2)-$(sec $((q2 + 480))):c_50" \
               "$(sec $q3)-$(sec $((q3 + 480))):d_75" \
               "$(sec $end)-$(sec $dur):e_cierre"; do
    span=${range%:*}; tag=${range##*:}
    yt-dlp -q -f "Audio_Only/bestaudio/worst" --download-sections "*$span" \
      -x --audio-format mp3 --audio-quality 5 -o "/audio/${id}_${tag}.%(ext)s" "$url"
    echo "OK ${id}_${tag} ($span)"
  done
done
