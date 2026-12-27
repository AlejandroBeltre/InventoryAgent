import random
from test_chronos2 import *
def show(n, d, past, fut):
    c=(Covariate("promotion",tuple(past),tuple(fut)),)
    r=Chronos2().forecast([request(d,len(fut),c),request(d,len(fut))])
    print(n,"with",[str(p.median) for p in r[0].periods],"without",[str(p.median) for p in r[1].periods])
old=[10,10,10,40,10,10,40,10,10,10,10,40]*5
for h in (1,4,8): show(f"old h{h}",old,[float(v==40) for v in old],[1.]*h)
for n in (60,104,156,312):
    for rate in (.25,.5):
        r=random.Random(n); past=[float(r.random()<rate) for _ in range(n)]
        d=[40 if x else 10 for x in past]
        for f in ([0.,1.,0.,1.],[1.],[0.,1.]*4): show(f"n{n} rate{rate}",d,past,f)
        noisy=[max(0,round(v+r.gauss(0,3))) for v in d]
        show(f"noisy n{n} rate{rate}",noisy,past,[0.,1.,0.,1.])
