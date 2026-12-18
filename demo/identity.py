"""Demo-only stand-ins for bureau and KYC providers (no network, no real data)."""
import hashlib


def synthetic_identity(id_type,id_number):
    """Demo-only stand-in for bureau and KYC providers: the same ID always gets the same score."""
    value=int(hashlib.sha256(f"{id_type}:{id_number}".encode()).hexdigest()[:8],16)
    return {"bureau_score":620+value%231,"ovd_provided":True}  # 620-850, the training range


def demo_pan(low,high,prefix):
    """First synthetic PAN whose demo score falls in [low, high]."""
    for n in range(10000):
        pan=f"{prefix}{n:04d}Z"
        if low<=synthetic_identity("PAN",pan)["bureau_score"]<=high:return pan
    raise RuntimeError("No synthetic PAN in range")


def demo_aadhaar(low,high,seed=0):
    """First synthetic Aadhaar number whose demo score falls in [low, high]."""
    for n in range(100000):
        number=f"9{seed:03d}{n:08d}"
        if low<=synthetic_identity("AADHAAR",number)["bureau_score"]<=high:return number
    raise RuntimeError("No synthetic Aadhaar in range")
