"""An owner-controlled location can still be a link out of the isolation scope."""
import os
from pathlib import Path
import subprocess
import sys

from validate import Site, Watch


def check(root, prefix):
    case = Site(root, prefix)
    case.set("one")
    answer,_,_ = case.run("redirect-control","--preview-cache","off")
    outside = root/"outside"
    outside.mkdir()
    marker = outside/"preserve"
    marker.write_bytes(b"foreign")
    for path in (case.packs,case.pins):
        if os.name == "nt":
            subprocess.run(["cmd.exe","/d","/c","mklink","/J",path,outside],
                           capture_output=True, check=True)
        else:
            path.symlink_to(outside,target_is_directory=True)
        witness=Watch(outside)
        try:
            result,rows,_=case.run("redirect-"+path.name)
            assert result==answer and len(rows)==1 and rows[0]["source"]=="unavailable"
            assert not rows[0]["fresh"] and not witness.changed()
            assert list(outside.iterdir())==[marker] and marker.read_bytes()==b"foreign"
        finally:
            witness.close()
            if os.name=="nt":
                path.rmdir()
            else:
                path.unlink()


if __name__=="__main__":
    check(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve())
