import json
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from PySide6.QtGui import QImage
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from app.logic.gamebar_bridge import GameBarBridge
from tests.test_kill_icon_gif import two_frame_gif

APP=QApplication.instance() or QApplication([])


class GameBarContractTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='nt' and shutil.which('powershell.exe'),'UWP contract parser requires Windows')
    def test_actual_python_image_and_single_gif_states_pass_widget_csharp_parser(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);bridge=GameBarBridge(root=root/'bridge',auto_timer=False)
            try:
                bridge.configure(True,True,(1920,1080))
                image=QImage(20,20,QImage.Format_ARGB32);image.fill(Qt.red)
                snapshots=[]
                def snapshot():
                    bridge.tick();deadline=time.monotonic()+3
                    while bridge.stats()['pending'] and time.monotonic()<deadline:
                        APP.processEvents();time.sleep(.005)
                    self.assertEqual(bridge.stats()['pending'],0)
                    snapshots.append((root/'bridge/state.json').read_text(encoding='utf-8'))
                bridge.present_image('flash',image,(0,0,1920,1080));snapshot()
                source=root/'single.gif';source.write_bytes(two_frame_gif(loop=0,colours=(1,)))
                bridge.present_path('kill',str(source),(700,700,320,320));snapshot()
                script=root/'check.ps1'
                script.write_text('''param([string]$ProtocolPath)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object Text.UTF8Encoding($false)
Add-Type -Path $ProtocolPath -ReferencedAssemblies @('System.Runtime.Serialization.dll','System.Core.dll','System.Xml.dll')
$results=@()
$inputJson=[Console]::In.ReadToEnd()
foreach($line in ($inputJson -split "`n")) {
 if(-not $line.Trim()){continue}
 $doc=$line | ConvertFrom-Json
 $state=$null;$parseMessage=''
 $accepted=[CS2Toolkit.GameBar.Protocol]::TryParse([Text.Encoding]::UTF8.GetBytes($line),[long]($doc.published_at_ms+1),[ref]$state,[ref]$parseMessage)
 $results+=@{accepted=$accepted;error=$parseMessage}
}
ConvertTo-Json -InputObject $results -Compress
''',encoding='utf-8-sig')
                protocol=Path(__file__).resolve().parents[1]/'gamebar/CS2Toolkit.GameBar/Protocol.cs'
                result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass',
                                       '-File',str(script),'-ProtocolPath',str(protocol)],
                                      input='\n'.join(snapshots),text=True,encoding='utf-8',errors='replace',capture_output=True,timeout=30)
                self.assertEqual(result.returncode,0,result.stderr+result.stdout)
                parsed=json.loads(result.stdout.strip().lstrip('\ufeff'))
                self.assertEqual(len(parsed),2)
                self.assertTrue(all(item['accepted'] for item in parsed),parsed)
            finally:bridge.close(wait=True)


if __name__=='__main__':unittest.main()
