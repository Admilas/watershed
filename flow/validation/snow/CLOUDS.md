# Keeping cloud out of the snow count

Checked 2026-12-30 on 10 sq mi squares around Ashton, Dingford and
Britannia, every Sentinel-2 pass March to October 2024 and June to October
2023 (about 280 acquisition dates).

## How it was measured

Snow barely changes over a few days in spring and summer, and fresh snow
doesn't appear and vanish within a week. So for each partly cloudy pass,
take the nearest almost cloud-free pass (under 2% flagged cloud) on each
side, both within 12 days. A pixel called snow on the cloudy pass but bare
on both clear passes is counted as false snow. Real-snow loss is measured on
the clear passes themselves: how much of the snow the old classifier found
is still found.

## What was leaking

- **Cloud edges and thin cloud next to cloud.** Sen2Cor's classification
  leaves them as "unclassified" or "dark", and they look like dirty snow
  (NDSI 0.41-0.58). Seen at all three sites, e.g. Dingford 2023-08-23
  (99% cloud, the 1% left over all called snow) and Britannia 2024-08-27
  (26% of the visible area called snow, all of it haze).
- **Murky water.** At Britannia the square takes in Howe Sound. Its
  glacial-silt water (and haze over it) passes the NDSI test but is dark in
  near infrared; it was being called snow on most passes, and on
  2023-07-22 it made the square read 8% snow in July (now 0%).

## What changed (`snowcover.classify`)

1. Every pixel within 3 pixels (60 m) of flagged cloud counts as cloud.
2. Within 20 pixels (400 m) of cloud or cloud shadow, only clear-cut snow
   (NDSI above 0.6) counts; a doubtful pixel there is treated as hidden by
   cloud, not as bare ground, so the snow share isn't pushed down.
3. Snow must be at least 0.4 as bright in near infrared (B8A) as in green.
   Snow is 0.7-1.0 even in shadow; murky water is 0.15-0.35.

## Result

| | Ashton | Dingford | Britannia |
| --- | --- | --- | --- |
| False snow on cloudy passes, before | 326 px | 845 px | 15,569 px |
| ... after | 123 px (-62%) | 59 px (-93%) | 1,674 px (-89%) |
| Real snow kept on clear passes | 99.4% | 99.2% | n/a |
| Visible area kept | 97% | 98% | 97% |

What's left at Britannia is mostly haze over the sea that Sen2Cor doesn't
flag at all. Ice cloud labelled "snow" by Sen2Cor with a clean-snow
spectrum and no flagged cloud nearby can still get through; no such case
turned up in this sample. Winter (November to February) was not part of the
check.
