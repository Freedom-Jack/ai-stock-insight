"""NTFS access controls for the Windows credential directory."""

import win32api
import win32con
import win32security as security
from ntsecuritycon import FILE_ALL_ACCESS


def check_access(path, *, create=False):
    token = security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    user = security.GetTokenInformation(token, security.TokenUser)[0]
    flags = security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION
    descriptor = security.GetNamedSecurityInfo(str(path), security.SE_FILE_OBJECT, flags)
    system = security.CreateWellKnownSid(security.WinLocalSystemSid)
    admins = security.CreateWellKnownSid(security.WinBuiltinAdministratorsSid)
    if descriptor.GetSecurityDescriptorOwner() not in (user, system, admins):
        raise ValueError("Credential storage must belong to the service user.")
    if create:
        acl = security.ACL()
        inherit = win32con.CONTAINER_INHERIT_ACE | win32con.OBJECT_INHERIT_ACE
        for sid in (user, system):
            acl.AddAccessAllowedAceEx(security.ACL_REVISION, inherit, FILE_ALL_ACCESS, sid)
        security.SetNamedSecurityInfo(str(path), security.SE_FILE_OBJECT,
                                      security.DACL_SECURITY_INFORMATION | security.PROTECTED_DACL_SECURITY_INFORMATION,
                                      None, None, acl, None)
        return
    acl = descriptor.GetSecurityDescriptorDacl()
    # Python's private-directory ACL can grant access through the OWNER RIGHTS SID.
    allowed = (user, system, admins, security.ConvertStringSidToSid("S-1-3-4"))
    if acl is None or any(acl.GetAce(i)[-1] not in allowed for i in range(acl.GetAceCount())):
        raise ValueError("Credential storage grants access outside the service identity.")
