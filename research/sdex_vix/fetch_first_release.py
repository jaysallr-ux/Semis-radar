import os, pandas as pd
import compare_fred as C

BASE = os.path.dirname(os.path.abspath(__file__))
j = C.get("series/observations", {"series_id": "NASDAQSDEX", "observation_start": "2023-06-01", "output_type": 4, "realtime_start": "1776-07-04", "realtime_end": "9999-12-31"})
df = pd.DataFrame(j["observations"])[["date", "realtime_start", "value"]]
df.to_csv(os.path.join(BASE, "output", "fred_first_release_sdex.csv"), index=False)
print(len(df), df.tail(3).to_dict("records"))
