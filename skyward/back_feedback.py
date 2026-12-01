"""Tune only SystemUI's back-gesture threshold feedback for Flyme mEngine."""
from pathlib import Path
import re,sys,xml.etree.ElementTree as E
def tune(xml:bytes)->bytes:
    expected={23:(25,6,"click"),24:(15,4,"tick")}
    after=xml
    for key,(amp,ms,effect) in expected.items():
        pat=rb'(<constant\s+id="'+str(key).encode()+rb'"\s*>\s*<vibration-effect>)\s*(<waveform-effect>\s*<waveform-entry\s+amplitude="'+str(amp).encode()+rb'"\s+durationMs="'+str(ms).encode()+rb'"\s*/>\s*</waveform-effect>)'
        def convert(m):
            entry=b'<predefined-effect name="'+effect.encode()+b'"/>'
            return m[1]+b'\n            '+entry.ljust(len(m[0])-len(m[1])-13)
        after,n=re.subn(pat,convert,after)
        if n!=1:raise ValueError(f'unexpected source for constant {key}')
    a,b=E.fromstring(xml),E.fromstring(after)
    def other(root):
        return [E.tostring(c) for c in root.findall("constant") if int(c.get("id")) not in expected]
    if len(after)!=len(xml) or other(a)!=other(b):raise ValueError('other effects would change')
    for key, (_, _, effect) in expected.items():
        element = b.find(f'constant[@id="{key}"]/vibration-effect/predefined-effect')
        if element is None or element.get('name') != effect:
            raise ValueError(f'missing {effect} for constant {key}')
    return after
def patch_back_feedback(image):
    from adapt import read,replace
    path='/etc/haptic_feedback_customization.xml'
    old=read(image,'cat '+path);replace(image,path,[(old,tune(old))])
if __name__=='__main__':
    Path(sys.argv[2]).write_bytes(tune(Path(sys.argv[1]).read_bytes()))
