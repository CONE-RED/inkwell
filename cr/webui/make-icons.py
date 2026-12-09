# Generates the Inkwell icon set (fountain-pen nib) into static/:  python cr/webui/make-icons.py cr/webui/static
# Needs Pillow. Maskable icon keeps the nib inside the 80% safe zone; apple-touch-icon is opaque (iOS rounds it).
import sys
from PIL import Image, ImageDraw
BG=(201,100,66); FG=(250,246,239)
S=4096  # supersample of 1024
def bez(p0,p1,p2,p3,n=60):
    return [(((1-t)**3)*p0[0]+3*((1-t)**2)*t*p1[0]+3*(1-t)*t*t*p2[0]+t**3*p3[0],
             ((1-t)**3)*p0[1]+3*((1-t)**2)*t*p1[1]+3*(1-t)*t*t*p2[1]+t**3*p3[1]) for t in [i/n for i in range(n+1)]]
def render(size, scale=1.0, rounded=False):
    k=S/1024
    im=Image.new("RGBA",(S,S),BG+(255,) if not rounded else (0,0,0,0))
    d=ImageDraw.Draw(im)
    if rounded: d.rounded_rectangle([0,0,S-1,S-1],radius=int(225*k),fill=BG)
    c=512
    def P(x,y): return (c+(x-c)*scale)*k,(c+(y-535)*scale)*k
    # nib body
    pts=[(380,300),(644,300)]
    pts+=bez((644,300),(700,420),(690,520),(600,640))
    pts+=bez((600,640),(560,700),(530,770),(512,850))
    pts+=bez((512,850),(494,770),(464,700),(424,640))
    pts+=bez((424,640),(334,520),(324,420),(380,300))
    d.polygon([P(*p) for p in pts],fill=FG)
    # collar
    x0,y0=P(372,218); x1,y1=P(652,282)
    d.rounded_rectangle([x0,y0,x1,y1],radius=int(14*k*scale),fill=FG)
    # slit + breather hole
    w=int(16*k*scale)
    d.line([P(512,520),P(512,852)],fill=BG,width=w)
    cx,cy=P(512,500); r=40*k*scale
    d.ellipse([cx-r,cy-r,cx+r,cy+r],fill=BG)
    return im.resize((size,size),Image.LANCZOS)
out=sys.argv[1]
render(512,1.0).save(f"{out}/inkwell-512.png")
render(192,1.0).save(f"{out}/inkwell-192.png")
render(512,0.8).save(f"{out}/inkwell-maskable-512.png")   # maskable: inside the 80% safe zone
render(180,1.0).convert("RGB").save(f"{out}/apple-touch-icon.png")  # iOS: opaque, it rounds itself
render(96,1.1,rounded=True).save(f"{out}/favicon-96x96.png")
render(64,1.1,rounded=True).save(f"{out}/favicon.png")
render(64,1.1,rounded=True).save(f"{out}/favicon.ico",sizes=[(16,16),(32,32),(48,48),(64,64)])

# SVG favicon: same geometry, rounded square
def svg(scale=1.1):
    c=512
    P=lambda x,y: (round(c+(x-c)*scale,1), round(c+(y-535)*scale,1))
    pts=[(380,300),(644,300)]
    pts+=bez((644,300),(700,420),(690,520),(600,640),20)
    pts+=bez((600,640),(560,700),(530,770),(512,850),20)
    pts+=bez((512,850),(494,770),(464,700),(424,640),20)
    pts+=bez((424,640),(334,520),(324,420),(380,300),20)
    poly=" ".join(f"{x},{y}" for x,y in (P(*p) for p in pts))
    (x0,y0),(x1,y1)=P(372,218),P(652,282)
    (sx0,sy0),(sx1,sy1)=P(512,520),P(512,852)
    hx,hy=P(512,500)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">'
            f'<rect width="1024" height="1024" rx="225" fill="#c96442"/>'
            f'<polygon points="{poly}" fill="#faf6ef"/>'
            f'<rect x="{x0}" y="{y0}" width="{round(x1-x0,1)}" height="{round(y1-y0,1)}" rx="{round(14*scale,1)}" fill="#faf6ef"/>'
            f'<line x1="{sx0}" y1="{sy0}" x2="{sx1}" y2="{sy1}" stroke="#c96442" stroke-width="{round(16*scale,1)}"/>'
            f'<circle cx="{hx}" cy="{hy}" r="{round(40*scale,1)}" fill="#c96442"/></svg>\n')
open(f"{out}/favicon.svg","w").write(svg())
