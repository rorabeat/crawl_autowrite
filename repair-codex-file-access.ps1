$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$targetFiles = @(
    'shopping_ui.py'
    'tests\test_shopping_ui.py'
    'source\NaverAutoWrite\login_session\session.py'
    'memory-bank\handoff.md'
    'memory-bank\dashboard.html'
)
$targetSids = @(
    'S-1-5-21-2100074044-1775910761-2018385334-1577854880'
    'S-1-5-21-3205255606-3304692008-117530501-2912812507'
)

foreach ($targetFile in $targetFiles) {
    try {
        $acl = Get-Acl -LiteralPath $targetFile
        foreach ($sidText in $targetSids) {
            $sid = [System.Security.Principal.SecurityIdentifier]::new($sidText)
            $rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
                $sid,
                [System.Security.AccessControl.FileSystemRights]::Modify,
                [System.Security.AccessControl.AccessControlType]::Allow
            )
            $acl.AddAccessRule($rule)
        }
        Set-Acl -LiteralPath $targetFile -AclObject $acl
        Write-Host "OK: $targetFile"
    } catch {
        Write-Host "FAILED: $targetFile - $($_.Exception.Message)"
    }
}
