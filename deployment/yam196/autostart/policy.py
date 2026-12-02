import sys,time
sys.path.insert(0,'/home/ai/colosseum-unified-ui-yam2')
from station import Station
from client_gui_maintenance import ClientGUIMaintenance
s=Station.load('/home/ai/colosseum-unified-ui-yam2/configs/yam2.local.yaml')
c=s.load_client_config()
m=ClientGUIMaintenance('http://127.0.0.1:8770',s.file('client_root'),c.robot_type,c.institution)
end=time.monotonic()+120
while True:
 try:
  state=m.assert_idle()
  break
 except Exception:
  if time.monotonic()>end: raise
  time.sleep(1)
result=m.set_policy('--stop' not in sys.argv)
if not result.get('ok'): raise RuntimeError(result.get('detail','Policy startup failed'))
print('Policy stopped' if '--stop' in sys.argv else 'Policy ready; models load on demand')
