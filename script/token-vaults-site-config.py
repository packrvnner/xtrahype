#!/usr/bin/env python3
"""The site's settings for the token vaults (script/token-vaults-data.py), kept out of site/deployment.json until a
vault is launched.

site/deployment.json is published with the site and shared by everyone working in this folder, so a vault's
entries are added to it only when that vault exists on the chain and the site is about to be published. This script
reads the chain first and only ever adds vaults that are there and read back as built.

  python3 script/token-vaults-site-config.py                 says which vaults are launched and which of those the
                                                             settings already list; changes nothing
  python3 script/token-vaults-site-config.py --apply         adds every launched vault that reads back as built to
                                                             site/deployment.json (read, change, write: everything
                                                             else in the file is kept). --only id,id limits it;
                                                             --verified id,id marks those as exact matches on Sourcify
  python3 script/token-vaults-site-config.py --fork [port]   writes site/deployment.token-vaults-fork.json: the live
                                                             settings plus the vaults found on a local fork (default
                                                             8621), reading Elysium from that fork. Open
                                                             http://localhost:4174/?deployment=deployment.token-vaults-fork.json&devwallet=1
                                                             and delete the file afterwards (it is never published)

What a vault adds to the settings:
  tokens        its coin (address, 18 decimals)
  pools.priced  where the coin's price is read: its main pool (the price word's slot in that pool's manager, what the
                pool pairs the coin with, and which way round it lists them)
  vaults        the vault's entry, after the NVDAx-USDC vault and before the replaced ones
"""
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(ROOT, "site")
ENV = {**os.environ, "PATH": os.path.expanduser("~/.foundry/bin") + ":" + os.environ["PATH"], "ETH_RPC_TIMEOUT": "120"}
D = json.load(open(os.path.join(SITE, "tools", "token-vaults-data.json")))
arg = lambda flag: sys.argv[sys.argv.index(flag) + 1].split(",") if flag in sys.argv and len(sys.argv) > sys.argv.index(flag) + 1 and not sys.argv[sys.argv.index(flag) + 1].startswith("--") else None
FORK = "--fork" in sys.argv
PORT = (arg("--fork") or ["8621"])[0]
RPC = f"http://127.0.0.1:{PORT}" if FORK else "https://rpc.elysium.kinetiq.xyz"
ONLY, VERIFIED = arg("--only"), arg("--verified") or []
Z = "0x0000000000000000000000000000000000000000"


def cast(*args):
    time.sleep(0 if FORK else 0.16)   # the public RPC allows about 7 requests a second
    r = subprocess.run(["cast", *args, "--rpc-url", RPC], capture_output=True, text=True, env=ENV)
    return r.stdout.strip() if r.returncode == 0 else None


def launched(v):
    """None when the vault is not on the chain; otherwise the list of settings that do not read back as built (empty = good)."""
    if (cast("code", v["vault"]) or "0x") == "0x":
        return None
    want = {"feeRecipient()(address)": D["feeTo"], "owner()(address)": D["owner"], "poolId()(bytes32)": v["pool"],
            "token1()(address)": v["key"]["currency1"], "depositCap()(uint256)": v["cap"]}
    return [k for k, w in want.items() if ((cast("call", v["vault"], k) or "").split() or [""])[0].lower() != str(w).lower()]


def fee_tier(fee):
    pct = fee / 10000
    return f"{pct:.2f}%" if round(pct, 2) == pct else f"{pct:g}%"


SHARE = "Depositors keep 80% of the trading fees; of the rest, 4% goes to the creator wallet and 16% to the reserve."


def about(v):
    coin = f"{v['coin']} ({v['sym']})" if v["coin"].lower() != v["sym"].lower() else v["sym"]
    risk = (f"{v['sym']} is a small community coin whose price can move a great deal in a day; the vault holds it, so the value of a "
            f"deposit moves with it. Xtrahype has no tie to the coin's project. ")
    if v["new"]:
        return (f"A vault for {coin} in a pool of its own, because the coin's main pool cannot take a vault. This vault is the only "
                f"liquidity in its pool, so the pool's price follows the market only when someone trades against the vault, and after a "
                f"large move the vault can sit in one token until trades come back. " + risk + SHARE)
    return (f"A vault for {coin} in an open pool beside the coin's main pool, which cannot take a vault. Other people provide liquidity "
            f"in the same pool, and the vault swaps its surplus token there itself whenever it moves its range. " + risk + SHARE)


def vault_entry(v, verified):
    coin_first = v["coinFirst"]
    e = {
        "id": v["id"], "name": v["name"],
        "token0": "HYPE" if v["pair"] == "HYPE" else (v["sym"] if coin_first else "USDC"),
        "token1": v["sym"] if (v["pair"] == "HYPE" or not coin_first) else "USDC",
        "feeTier": fee_tier(v["key"]["fee"]), "fee": v["key"]["fee"], "pool": v["pool"], "address": v["vault"], "feeTo": D["feeTo"],
    }
    if v["new"]:
        e.update({"priceSetter": D["priceSetter"], "alone": True})
    else:
        e.update({"swaps": True, "about": True})
    e["note"] = about(v)
    if verified:
        e["verified"] = True
    return e


def priced_entry(v):
    m = v["main"]
    e = {"sym": v["sym"], "slot": m["slot"], "base": m["vs"], "coinFirst": m["coinFirst"]}
    if m.get("manager"):
        e["manager"] = m["manager"]
    return e


def merged(cfg, vaults):
    """cfg with these vaults' entries added (or refreshed). Nothing else is touched."""
    for v in vaults:
        cfg["tokens"][v["sym"]] = {"address": v["token"], "decimals": 18}
        priced = cfg["pools"].setdefault("priced", [])
        priced[:] = [p for p in priced if p["sym"] != v["sym"]] + [priced_entry(v)]
        entry, lst = vault_entry(v, v["id"] in VERIFIED), cfg["vaults"]
        at = next((i for i, x in enumerate(lst) if x["id"] == entry["id"]), None)
        if at is not None:
            if lst[at].get("verified"):
                entry["verified"] = True
            lst[at] = entry
        else:
            # after the vaults in use, before the replaced ones
            last = max((i for i, x in enumerate(lst) if not x.get("retired")), default=len(lst) - 1)
            lst.insert(last + 1, entry)
    return cfg


def listed(cfg, v):
    return any(x["id"] == v["id"] and x["address"].lower() == v["vault"].lower() for x in cfg.get("vaults", [])) and v["sym"] in cfg.get("tokens", {}) \
        and any(p["sym"] == v["sym"] for p in cfg.get("pools", {}).get("priced", []))


live_path = os.path.join(SITE, "deployment.json")
cfg0 = json.load(open(live_path))
good = []
print("reading", RPC)
for v in D["vaults"]:
    if ONLY and v["id"] not in ONLY:
        continue
    state = launched(v)
    if state is None:
        print(f"  {v['name']:<13} not launched")
    elif state:
        print(f"  {v['name']:<13} ON THE CHAIN BUT NOT AS BUILT ({', '.join(state)}): left out")
    else:
        good.append(v)
        print(f"  {v['name']:<13} launched, reads back as built" + ("; in the site's settings" if listed(cfg0, v) else "; NOT in the site's settings yet"))

if FORK:
    cfg = merged(json.load(open(live_path)), good)
    cfg["label"] = f"Elysium fork on port {PORT} (token vaults rehearsal)"
    cfg["elysium"]["rpc"] = RPC
    out = os.path.join(SITE, "deployment.token-vaults-fork.json")
    open(out, "w").write(json.dumps(cfg, indent=2, ensure_ascii=False))
    print("wrote", os.path.relpath(out, ROOT), f"with {len(good)} vault(s)")
elif "--apply" in sys.argv:
    if not good:
        raise SystemExit("nothing to add: no vault is launched (or none of those asked for)")
    text = open(live_path).read()                      # read again right here: others edit this file
    want = merged(json.loads(text), good)
    new = json.dumps(want, indent=2, ensure_ascii=False)   # the file's own layout: two spaces, no final newline
    assert json.loads(new) == want and all(listed(json.loads(new), v) for v in good)
    open(live_path, "w").write(new)
    print(f"site/deployment.json now lists {len(good)} token vault(s): {', '.join(v['id'] for v in good)}")
