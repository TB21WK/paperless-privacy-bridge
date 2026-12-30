import datetime as dt
import email.utils
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock,patch

sys.path.insert(0,str(Path(__file__).parents[1]))
import bridge
import live


class VersionTests(unittest.TestCase):
    def response(self,value):
        response=MagicMock()
        response.__enter__.return_value=response
        response.read.return_value=json.dumps(value).encode()
        response.headers.get.return_value=email.utils.format_datetime(dt.datetime.now(dt.timezone.utc),usegmt=True)
        return response

    def test_inventory_uses_same_explicit_api_contract_as_gateway(self):
        opener=MagicMock();opener.open.return_value=self.response({'count':0,'results':[],'next':None})
        with patch.object(bridge.Path,'read_text',return_value='synthetic-key'),patch.object(bridge.urllib.request,'build_opener',return_value=opener):
            api=bridge.Paperless();api.get('/api/documents/?page=1')
        self.assertEqual(opener.open.call_args.args[0].get_header('Accept'),'application/json; version=10')

    def test_local_version_negotiation_is_never_added_to_anthropic(self):
        opener=MagicMock();opener.open.return_value=self.response({})
        with patch.object(live.Path,'read_text',return_value='synthetic-key'),patch.object(live.urllib.request,'build_opener',return_value=opener):
            client=live.Client(None,live.Policy())
            client._request('http://PaperlessNGX:8000/api/documents/900/','PATCH',{'title':'Synthetic'},'/synthetic',False)
            self.assertEqual(opener.open.call_args.args[0].get_header('Accept'),'application/json; version=10')
            client._request('https://api.anthropic.com/v1/messages','POST',{},'/synthetic',True)
            self.assertEqual(opener.open.call_args.args[0].get_header('Accept'),'application/json')


if __name__=='__main__':unittest.main()
