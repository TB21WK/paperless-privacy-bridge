"""Build-time, exact-source guarded extension of installed Paperless source (runtime 3.4.2, image label 3.3.3)."""
import argparse
import ast
import hashlib
from pathlib import Path

EXPECTED={
'documents/views.py':'07c836f31036a98105866035620fbe576559d95d344c1734cdd5d1774852e270',
'paperless/urls.py':'ecc66cab999f5a168de44f61269119e981c5a4c3f93512a5c734e8a704adc1ae',
'documents/templates/index.html':'084e3a6322f0b1a8c7b7e76bfdb5029c71266a840cb646c3d884aaa3b1539583',
}

def patched(files):
    for name,sha in EXPECTED.items():
        if hashlib.sha256(files[name].encode()).hexdigest()!=sha: raise ValueError('unsupported_paperless_source_'+name)
    views=files['documents/views.py']
    marker='    def ai_suggestions(self, request, pk=None):\n'
    if views.count(marker)!=1: raise ValueError('ambiguous_suggestions_method')
    views=views.replace(marker,marker+'        from privacy_bridge_native import suggestions as native_suggestions\n        return native_suggestions(self, request, pk)\n',1)
    action_marker='    @action(\n        methods=["get"],\n        detail=True,\n        filter_backends=[],\n        url_path="ai_suggestions",\n    )'
    addition='''    @action(methods=["get", "post"], detail=True, filter_backends=[], url_path="privacy_review", permission_classes=[__import__('privacy_bridge_native').ReviewPermission])
    def privacy_review(self, request, pk=None):
        from privacy_bridge_native import review
        return review(self, request, pk)

'''
    if views.count(action_marker)!=1: raise ValueError('unsupported_action_declaration')
    addition+='''    @action(methods=["post"], detail=True, filter_backends=[], url_path="privacy_save_review", permission_classes=[__import__('privacy_bridge_native').ReviewPermission])
    def privacy_save_review(self, request, pk=None):
        from privacy_bridge_native import save_review
        return save_review(self, request, pk)

'''
    views=views.replace(action_marker,addition+action_marker,1)
    update_marker='    def update(self, request, *args, **kwargs):\n'
    if views.count(update_marker)!=1:raise ValueError('unsupported_update_method')
    views=views.replace(update_marker,'''    def update(self, request, *args, **kwargs):
        from privacy_bridge_native import guarded_update
        return guarded_update(self, request, lambda: self._privacy_original_update(request, *args, **kwargs))

    def _privacy_original_update(self, request, *args, **kwargs):
''',1)
    setting='        ui_settings["ai_enabled"] = ai_config.ai_enabled\n'
    if views.count(setting)!=1: raise ValueError('unsupported_ui_settings')
    views=views.replace(setting,setting+'        ui_settings["general-settings:document-editing:auto-suggest"] = False\n        ui_settings["general-settings:document-editing:suggestion-source"] = "ai"\n',1)
    urls=files['paperless/urls.py']+'\n# Version-bound privacy bridge assets. No user data or credentials in assets.\nfrom privacy_bridge_native import native_script, native_style\nurlpatterns = [path("privacy-bridge/native.js", native_script, name="privacy_bridge_script"), path("privacy-bridge/native.css", native_style, name="privacy_bridge_style")] + urlpatterns\n'
    index=files['documents/templates/index.html'].replace('</head>', '\t<link rel="stylesheet" href="{% url \'privacy_bridge_style\' %}">\n\t<script src="{% url \'privacy_bridge_script\' %}"></script>\n</head>',1)
    ast.parse(views);ast.parse(urls)
    return {'documents/views.py':views,'paperless/urls.py':urls,'documents/templates/index.html':index}

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--root',default='/usr/src/paperless/src');args=parser.parse_args()
    root=Path(args.root)
    source={name:(root/name).read_text() for name in EXPECTED}
    output=patched(source)
    for name,text in output.items():(root/name).write_text(text)
    print('installed_paperless_source_native_patch_applied')
