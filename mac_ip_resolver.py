import platform
import re
import socket
import ipaddress
import subprocess
import concurrent.futures

def normalize_mac(mac: str) -> str:
    """Normalizes any MAC address format (00-11-22... or 0:11:22...)
    into a standard 2-digit colon format (00:11:22:33:44:55).
    """
    clean_mac = mac.strip().replace("-", ":").lower()
    parts = clean_mac.split(":")
    if len(parts) == 6:
        return ":".join(part.zfill(2) for part in parts)
    return clean_mac

def get_arp_table():
    """Returns a list of dicts: [{'ip': '...', 'mac': '...'}]"""
    system = platform.system().lower()
    table = []

    if system == "linux":
        try:
            with open("/proc/net/arp", "r") as f:
                lines = f.readlines()[1:]
                for line in lines:
                    parts = line.split()
                    if len(parts) >= 4:
                        ip = parts[0]
                        mac = parts[3]
                        if mac != "00:00:00:00:00:00":
                            table.append({"ip": ip, "mac": normalize_mac(mac)})
            return table
        except Exception:
            pass
    
    try:
        if system == "windows":
            cmd = ["arp", "-a"]
        else:  # Mac
            # -n avoids slow DNS resolution
            cmd = ["arp", "-a", "-n"]

        output = subprocess.check_output(cmd, text=True)
        mac_pattern = r"([0-9a-fA-F]{1,2}[:-]){5}([0-9a-fA-F]{1,2})"
        ip_pattern = r"\b(?:\d{1,3}\.){3}\d{1,3}\b"
        
        for line in output.splitlines():
            mac_match = re.search(mac_pattern, line)
            ip_match = re.search(ip_pattern, line)
            if mac_match and ip_match:
                table.append({
                    "ip": ip_match.group(0),
                    "mac": normalize_mac(mac_match.group(0))
                })
    except Exception:
        pass
        
    return table

def ping_ip(ip: str) -> bool:
    """Pings an IP address to check if it's online."""
    system = platform.system().lower()
    if system == "windows":
        command = ["ping", "-n", "1", "-w", "1000", str(ip)]
    elif system == "linux":
        command = ["ping", "-c", "1", "-W", "1", str(ip)]        
    else:  # Mac
        command = ["ping", "-c", "1", "-t", "1", str(ip)]
    
    try:
        return subprocess.call(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0
    except Exception:
        return False

def scan_network(network_cidr: str):
    """
    Scans the network by sending ICMP pings.
    This forces the OS to send ARP requests, populating the local ARP cache.
    """
    try:
        network = ipaddress.IPv4Network(network_cidr, strict=False)
        with concurrent.futures.ThreadPoolExecutor(max_workers=100) as executor:
            executor.map(ping_ip, network.hosts())
    except ValueError:
        pass
        

def get_mac_from_ip(ip_address: str):
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.1)
        sock.sendto(b"", (ip_address, 5353))
        sock.close()
    except Exception:
        pass

    table = get_arp_table()
    for entry in table:
        if entry["ip"] == ip_address:
            return entry["mac"]
    return None

def get_ip_from_mac(mac_address: str):
    target_mac = normalize_mac(mac_address)
    table = get_arp_table()
    
    matches = [entry["ip"] for entry in table if entry["mac"] == target_mac]
    
    if not matches:
        return None
        
    online_matches = []
    for ip in matches:
        if ping_ip(ip):
            online_matches.append(ip)
            
    if online_matches:
        return online_matches[0]
        
    return matches[0]

if __name__ == "__main__":
    scan_network("192.168.101.0/24")
    res = get_arp_table()
    for item in res:
        print(f"{item['ip']} - {item['mac']}")
    pass
