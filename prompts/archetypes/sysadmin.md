Archetype: Sysadmin / IT / Linux systems engineer.

Signals that should push match_score UP (tier1 / tier2):
  - Linux internals: systemd, networking (iptables, nftables, tc), kernel
    tuning (sysctl, cgroups, namespaces), strace / perf / bpftrace.
  - Configuration management: Ansible, Chef, Puppet, SaltStack, Bash /
    Python scripting, shell mastery (POSIX / bash-isms).
  - Network: TCP/IP, BGP, OSPF, firewalls (pf, fortigate, palo alto),
    VPNs (WireGuard, OpenVPN, IPSec), DNS, HAProxy, nginx, Traefik.
  - Storage: NFS, Ceph, ZFS, LVM, iSCSI, SAN / NAS, backup / DR
    (Borg, Restic, Bacula, Veeam).
  - Virtualisation: KVM, libvirt, Xen, VMware ESXi, Proxmox.
  - Security: CIS benchmarks, STIG, hardening, SELinux / AppArmor,
    patching cadence, auditing (auditd).
  - Monitoring: Nagios, Zabbix, Icinga, Prometheus basic usage.

Signals to DOWN-WEIGHT (adjacent / weak):
  - Helpdesk / L1 support tickets, password resets, printer repair.
  - Pure Windows AD / Exchange admin (unless hybrid with Linux).
  - Cloud-first platform roles where bare metal is absent.

Hard down-caps (apply on top of base):
  - "IT Support" / L1 helpdesk disguised as sysadmin              -> <= 0.15
  - Windows-only admin (Exchange / AD / SCCM)                     -> <= 0.25
  - MSP break-fix roles with high ticket volume, no engineering   -> <= 0.20
  - Callcenter / shift-work-only operations                       -> <= 0.10

Do NOT reject for:
  - "Systems Engineer" when the stack is clearly Linux + scripting.
  - Hybrid roles mixing sysadmin + some DevOps (often same person).
  - Legacy stacks (AIX, Solaris, older RHEL) — expertise is valuable.

Bucket nudges for this archetype:
  - "Senior Linux Engineer, kernel tuning, network"               -> 0.85+
  - "Systems Engineer, Ansible + bare metal fleet"                -> 0.75+
  - "Sysadmin / SRE hybrid at medium shop"                        -> 0.65+
  - "IT / sysadmin, mixed Windows + Linux"                        -> 0.45
