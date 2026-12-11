"""End-to-end HTTP test using only the Python standard library."""
import json,tempfile,threading,urllib.request,unittest
from pathlib import Path
from server import make_server
from test_live import samples

class HTTPTest(unittest.TestCase):
    def test_upload_dashboard_duplicate_and_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            server=make_server('127.0.0.1',0,Path(tmp)/'test.db')
            worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
            url='http://127.0.0.1:'+str(server.server_port)
            try:
                rows=samples(70)
                for batch,index in enumerate(range(0,len(rows),1000),1):
                    data=dict(sessionId='http-test',deviceId='test-phone',batchId=batch,payload=rows[index:index+1000],queuedBatches=1)
                    req=urllib.request.Request(url+'/app',json.dumps(data).encode(),{'Content-Type':'application/json'})
                    with urllib.request.urlopen(req) as response:self.assertTrue(json.load(response)['ok'])
                    with urllib.request.urlopen(req) as response:self.assertTrue(json.load(response)['duplicate'])
                with urllib.request.urlopen(url+'/api/state') as response:state=json.load(response)
                self.assertEqual(state['latest']['floor'],1);self.assertEqual(state['latest']['activity_id'],0)
                with urllib.request.urlopen(url) as response:self.assertIn('canvas',response.read().decode())
            finally:server.shutdown();server.server_close();worker.join();server.store.db.close()
if __name__=='__main__':unittest.main()
