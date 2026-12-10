import socket,struct,time,sys
L=lambda p: struct.pack(">I",len(p))+p
def run(msgs, wait=1.0):
    s=socket.create_connection(("127.0.0.1",58017),timeout=3); time.sleep(0.5)
    s.sendall(L(b"HGENESIS-BANK-1"))
    for m in msgs: s.sendall(L(m)); time.sleep(0.15)
    s.settimeout(wait); out=b""
    try:
        while True:
            x=s.recv(65536)
            if not x: break
            out+=x
    except socket.timeout: pass
    s.close(); return out
if __name__=="__main__":
    ops=[]
    for a in sys.argv[1:]:
        k,_,v=a.partition("=")
        if k=="Q": ops.append(b"Q")
        elif k=="D": ops.append(b"D"+struct.pack(">d",float(v)))
        elif k.startswith("d"): ops.append(b"d"+bytes([int(k[1:])])+struct.pack(">d",float(v)))
        elif k.startswith("r"): ops.append(b"r"+bytes([int(k[1:])])+struct.pack(">d",float(v)))
        elif k.startswith("x:"): ops.append(b"x"+struct.pack(">d",float(v))+k[2:].encode())
        # transport/test ops: Tp, Ts, Tj=beat, Ta=0|1, Tm=0|1|2 (OFF/AUTO/ON), TL=on,start,dur
        elif k in ("Tp","Ts"): ops.append(b"T"+k[1].encode())
        elif k in ("Tj","TJ"): ops.append(b"T"+k[1].encode()+struct.pack(">d",float(v)))
        elif k in ("Ta","Tm"): ops.append(b"T"+k[1].encode()+bytes([int(v)]))
        elif k=="TL":
            on,st,du=v.split(","); ops.append(b"TL"+bytes([int(on)])+struct.pack(">dd",float(st),float(du)))
    r=run(ops)
    # replies are raw (not length-prefixed per earlier evidence); split on known starts
    print(r.decode("utf-8","replace").replace(" | ","\n  | "))
