"""Assemble pre-registration from verified public inventory. No seed access."""
from base import *
import oracle
if __name__=="__main__":
    audit=Path(sys.argv[1])
    inventory=load(audit/"preflight/inventory.json")
    ref=inventory.pop("679ddb2")
    files=ref.pop("files")
    for name,digest in files.items():
        assert hashfile(ROOT/name)==digest,name
    for info in inventory.values():
        del info["files"]
        assert ref["sdk"]==info["sdk"] and ref["lock"]==info["lock"]
    for folder in (HERE,ROOT/".github/workflows"):
        for path in folder.iterdir():
            if path.is_file() and path!=REG:
                files[path.relative_to(ROOT).as_posix()]=hashfile(path)
    obj=dict(base=ref,controls=inventory,inputs=files,whitelist=[],
             commitment=(audit/"commitment/commit.txt").read_text().strip(),
             specification=oracle.specification(),g5=dict(linux="v0.2.1",mac="v0.2.1",
             windows="362fda9 --rules v0.2",pairs=117))
    save(REG,obj)
    print(hashfile(REG),len(files))
