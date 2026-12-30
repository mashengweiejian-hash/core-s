"""Create the only private output parent for the hosted observer."""
import os
from pathlib import Path
import subprocess
from diagnostics import public

public()
root=Path.cwd().parent/"isolated"
assert not os.path.lexists(root) and root.parent==Path(os.environ["GITHUB_WORKSPACE"]).resolve()
root.mkdir(mode=0o700)
if os.name=="nt":
    subprocess.run(["pwsh","-NoProfile","-NonInteractive","-Command",
        """$ErrorActionPreference = 'Stop'
        $user=[System.Security.Principal.WindowsIdentity]::GetCurrent().User
        $s=New-Object System.Security.AccessControl.DirectorySecurity
        $s.SetAccessRuleProtection($true,$false)
        $s.SetOwner($user)
        $s.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
            $user, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
        Set-Acl -Path ../isolated -AclObject $s
        $read=Get-Acl ../isolated
        if (!$read.AreAccessRulesProtected -or $read.Access.Count -ne 1) { throw 'ACL verification' }
        """],check=True)
else:
    assert root.stat().st_mode&0o777==0o700 and root.stat().st_uid==os.getuid()
assert not any(root.iterdir())
