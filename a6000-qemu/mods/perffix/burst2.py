import socket,sys,time,hashlib,json,os
# HMP over unix socket: send key, then rapid screendumps; count distinct frames
SOCK='/tmp/a6kb/hmp.sock'; key=sys.argv[1]; n=int(sys.argv[2]); tag=sys.argv[3]; hold=int(sys.argv[4]) if len(sys.argv)>4 else 80
s=socket.socket(socket.AF_UNIX); s.connect(SOCK); s.settimeout(5)
def rd():
    b=b''
    while not b.endswith(b'(qemu) '):
        b+=s.recv(65536)
    return b
rd()
def cmd(c): s.sendall((c+'\n').encode()); return rd()
cmd('sendkey %s %d'%(key,hold))
t0=time.time(); hs=[]; ts=[]
for i in range(n):
    time.sleep(0.012)
    p='/tmp/a6kb/b%d.ppm'%i
    cmd('screendump '+p); ts.append(time.time()-t0); hs.append(hashlib.md5(open(p,'rb').read()).hexdigest())
changes=[ts[i] for i in range(1,n) if hs[i]!=hs[i-1]]
print(json.dumps({'tag':tag,'samples':n,'span_s':round(ts[-1],3),'distinct':len(set(hs)),'changes':len(changes),'first_change_s':round(changes[0],3) if changes else None,'last_change_s':round(changes[-1],3) if changes else None}))
