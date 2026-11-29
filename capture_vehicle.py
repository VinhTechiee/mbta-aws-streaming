import getpass, pathlib, sys
from urllib.parse import urlencode
sys.path.insert(0,str(pathlib.Path(__file__).parent/"producer"))
from handler import BASE, fetch
key=getpass.getpass("MBTA API key: ")
url=BASE+"/vehicles?"+urlencode({"filter[route]":"Red,Orange,1","include":"route,trip,stop","page[limit]":100})
body=fetch(url,key)
p=pathlib.Path(__file__).parent/"sample_data/mbta_vehicles_response.live.json"
p.write_bytes(body)
print(f"Saved {len(body)} bytes to {p}")
