"""Build the three printable parts and their assembly (millimetres).

python -m pip install cadquery-ocp-novtk==8.0.1.1.0
python build_collar.py --output output
The local X axis points right, Y toward the connectors, Z upward.
"""
import argparse
import io
import json
import math
import os
import tempfile
from pathlib import Path
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.StlAPI import StlAPI_Writer
from OCP.TopExp import TopExp_Explorer
from OCP.TopAbs import TopAbs_SOLID
from OCP.IFSelect import IFSelect_RetDone
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.TCollection import TCollection_ExtendedString, TCollection_HAsciiString
from OCP.TDocStd import TDocStd_Document
from OCP.TDataStd import TDataStd_Name
from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ColorGen
from OCP.XCAFApp import XCAFApp_Application
from OCP.Quantity import Quantity_Color, Quantity_TOC_RGB
from OCP.TopLoc import TopLoc_Location
from collar_geometry import *


BOARD_X=-5.0
BOARD_HALF=60.0
BOARD_SEAT=7.0
ACRYLIC_TOP=59.7783
AX,AY=66.8,-59.5
FAN_X,FAN_Y=2.5603,-8.565
TOP=70.0
PLATE_TOP=77.0
JOINT=8.0
WALL=1.8
POSTS=[(-73,-55),(-73,55),(73,55),(45.5,-67)]
PART_NAMES=['01_Base','02_Collar','03_Turntable']


def tray():
    # A peripheral ring and three continuous beams carry the original kit.
    base=cut(rounded(170,150,24,0,JOINT),rounded(163.4,143.4,21,-1,JOINT+2))
    for y in [-49,49]:
        beam=rounded(166.8,12.2,5.8,0,3.1,0,y)
        base=fuse(base,beam)
    base=fuse(base,rounded(11,148,5,0,2.5,BOARD_X,0))
    for sx in [-1,1]:
        x=BOARD_X+sx*51
        for sy in [-1,1]:
            y=sy*49
            base=fuse(base,rounded(16,12,3,2.8,BOARD_SEAT-2.8,x,y))
            # Side stops flank the bottom acrylic without clamping PCB edges.
            center=BOARD_X+sx*(BOARD_HALF+1.8)
            base=fuse(base,rounded(3,12,1.35,2.8,BOARD_SEAT+4.4-2.8,center,y))
        # Anterior/posterior location lips connect directly to the spine.
    for sy in [-1,1]:
        base=fuse(base,rounded(10,3,1.35,2.2,BOARD_SEAT+3.6-2.2,BOARD_X,sy*(BOARD_HALF+2.15)))
    for x,y in POSTS:
        if y < -60:
            pad=rounded(14,12,5.8,0,JOINT,x,y)
            brace=rounded(10,21,4.8,0,3.1,x,-58.5)
        else:
            pad=rounded(14.8,20,6.5,0,JOINT,x,y)
            end=1 if y>0 else -1
            brace=rounded(12,23,5,0,3.1,x,y+end*8)
        base=fuse(base,pad,brace)
        base=cut(base,cyl(x,y,-.2,1.75,JOINT+1),cyl(x,y,-.2,3.65,3.2))
    # Broad feet lands are accessible beside the screw heads.
    for x in [-56,56]:
        for y in [-67,67]:
            base=fuse(base,rounded(14,16,6,0,2.3,x,y),rounded(9,19,4,0,2.3,x,math.copysign(59.5,y)))
    return base


# (width, depth, corner radius, height at shoulder, drop at centre of front)
STATIONS=[
    (170,150,24,8,0),(174,154,26,14,0),(175,155,28,30,4),
    (175,155,28,46,16),(172.8,152.8,27,47.1,16),
    (173.8,153.8,27.5,48.4,16),(172.2,152.2,26.8,58.5,7),
    (168.2,148.2,25.3,66.6,0),(165.0,145.0,24,69,0),
    (162.2,142.2,22.8,TOP,0)]


def skin(stations,inset=0):
    return loft([profile(w-2*inset,d-2*inset,r-inset,z,drop) for w,d,r,z,drop in stations])


def service_window(a0,a1,z_top,plane):
    # Bottom-open apertures allow the cover to lift vertically over connectors.
    r=5
    def p(a,z):
        return (a,55,z) if plane=='rear' else (51,a,z)
    z0=JOINT-2
    s=r/math.sqrt(2)
    wire_edges=[line(p(a0,z0),p(a1,z0)),line(p(a1,z0),p(a1,z_top-r)),
        arc(p(a1,z_top-r),p(a1-r+s,z_top-r+s),p(a1-r,z_top)),
        line(p(a1-r,z_top),p(a0+r,z_top)),
        arc(p(a0+r,z_top),p(a0+r-s,z_top-r+s),p(a0,z_top-r)),
        line(p(a0,z_top-r),p(a0,z0))]
    return extrude(wire(wire_edges),(0,37,0) if plane=='rear' else (42,0,0))


def left_vent(y,z=39):
    # Rounded slot swept along an incline in the YZ plane.
    u,v=4.5,11.2
    w=2.6
    length=math.hypot(u,v)
    dy,dz=-v*w/length,u*w/length
    p=lambda yy,zz:(-95,yy,zz)
    lo,hi=(y-u,z-v),(y+u,z+v)
    a=p(lo[0]+dy,lo[1]+dz)
    b=p(hi[0]+dy,hi[1]+dz)
    c=p(hi[0]-dy,hi[1]-dz)
    d=p(lo[0]-dy,lo[1]-dz)
    return extrude(wire([line(a,b),arc(b,p(hi[0]+u*w/length,hi[1]+v*w/length),c),
        line(c,d),arc(d,p(lo[0]-u*w/length,lo[1]-v*w/length),a)]),(24,0,0))


def logo_tool():
    # Custom monoline 衣见 lettering. Rounded caps retain a printable stroke.
    strokes=[
        [(2.9,8.1),(3.7,7.2)],[(.3,6.2),(7.6,6.2)],[(4.2,6.1),(2.8,4.5),(.3,3)],
        [(2.8,4.3),(2.8,.4),(4.7,1.6)],[(4.1,5.5),(5.4,3.4),(7.6,.9)],[(7.1,4.7),(5.5,3.5)],
        [(10.1,3.2),(10.1,7.4),(15.8,7.4),(15.8,3.1)],[(13,6.1),(12.9,3.7),(12.2,2.1),(9.4,.4)],
        [(13.6,3.7),(13.6,1.2),(14.1,.6),(16,.6),(16.4,1.6)]]
    all_strokes=[]
    def pt(x,z):
        return (x-8.2,-80,17+z)
    for path in strokes:
        for (x1,z1),(x2,z2) in zip(path,path[1:]):
            dx,dz=x2-x1,z2-z1
            norm=math.hypot(dx,dz)
            dx,dz=.35*dx/norm,.35*dz/norm
            a,b,c,d=[pt(*q) for q in [(x1-dz,z1+dx),(x2-dz,z2+dx),(x2+dz,z2-dx),(x1+dz,z1-dx)]]
            w=wire([line(a,b),arc(b,pt(x2+dx,z2+dz),c),line(c,d),arc(d,pt(x1-dx,z1-dz),a)])
            all_strokes.append(extrude(w,(0,6,0)))
    # Keep the depth constant across the front's gentle draft.
    return fuse(all_strokes[0],*all_strokes[1:])


def collar():
    outer=skin(STATIONS)
    inner_stations=[(*STATIONS[0][:3],6,0),*STATIONS[:-2],(166.4,146.4,24.5,TOP-2.0,0)]
    shell=cut(outer,skin(inner_stations,WALL))
    shell=cut(shell,service_window(-66,57.5,59.7,'rear'),service_window(-47,53,59.7,'right'))
    # Stationary, side-loading cable guide. Its 4.3 mm mouth faces out of
    # the right service window; the return loop is free to move at the camera.
    guide=rounded(7.6,9,2.7,52.4,16.0,80.4,13)
    cable_bore=transform(cyl(0,0,0,2.85,14),-90,(1,0,0),translation=(81.45,6,56.0))
    guide=cut(guide,cable_bore,box(81.45,6,52.2,88,21,58.15))
    shell=fuse(shell,guide)
    for y in range(-44,46,12):
        shell=cut(shell,left_vent(y))
    # The single generous opening reveals the existing acrylic fan guard.
    fan_mouth=loft([profile(w,d,r,z,x=FAN_X,y=FAN_Y) for w,d,r,z in [
        (56,53,23,63),(56,53,23,67.3),(60.2,57.2,25.1,68.7),
        (65,62,27.5,70),(65,62,27.5,72)]])
    shell=cut(shell,fan_mouth)
    for x in [-49,-40,-31]:
        shell=cut(shell,rounded(3.8,13,1.8,64,10,x,-48))
    # Compression posts are continuous from roof to plinth, printable roof down.
    for x,y in POSTS:
        post=cyl(x,y,JOINT,4.7,TOP-1.8-JOINT)
        shell=fuse(shell,post)
        shell=cut(shell,cyl(x,y,JOINT-.2,1.7,11),hexagon(x,y,11.5,5.8,2.75))
        # Slide an M3 nut into the pocket from the accessible centre direction.
        if x<0:
            entry=box(x,y-2.9,11.5,x+6,y+2.9,14.25)
        else:
            entry=box(x-6,y-2.9,11.5,x,y+2.9,14.25)
        shell=cut(shell,entry)
    # Soft anti-lift stops above the four corner regions of the acrylic cover.
    for x in [BOARD_X-49,BOARD_X+49]:
        for y in [-49,49]:
            bottom=ACRYLIC_TOP+.70
            shell=fuse(shell,rounded(8,8,2.8,bottom,TOP-1.8-bottom,x,y))
    # Bearing land is thick locally; the outer face stays flat for bed adhesion.
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCone
    pedestal=BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(AX,AY,TOP-4.2),gp_Dir(0,0,1)),17.8,20.7,2.4).Shape()
    shell=fuse(shell,pedestal,cyl(AX,AY,TOP-1.80,20.7,1.80))
    shell=cut(shell,cyl(AX,AY,TOP-5,4.35,6),
        annular_slot(AX,AY,TOP-5,15,2.25,-10,190,6))
    for s in [-1,1]:
        shell=cut(shell,cyl(AX+s*10,AY,TOP-.42,1.62,.62))
    engraving=intersection(logo_tool(),cut(outer,skin(STATIONS,.60)))
    shell=cut(shell,engraving)
    return shell


def turntable():
    plate=loft([profile(w,d,r,z,x=AX,y=AY) for w,d,r,z in [
        (104,60,11.5,73.7),(109,65,13.5,74.5),(112,68,15,76.0),(112,68,15,PLATE_TOP)]])
    rotor=cyl(AX,AY,TOP,19.5,3.9)
    journal=cyl(AX,AY,TOP-4.8,4,5.5)
    pin=cyl(AX+15,AY,TOP-3.2,1.85,4)
    plate=fuse(plate,rotor,journal,pin)
    for s in [-1,1]:
        plate=fuse(plate,cyl(AX+s*10,AY,TOP-.30,1.25,.7))
    plate=cut(plate,cyl(AX,AY,TOP-5,1.75,15),hexagon(AX,AY,PLATE_TOP-2.7,5.8,3))
    # Edge-open strain-relief hook. Cable pushes in laterally without threading USB-A.
    # Put the hook beneath the tape surface, at the rear side of the rotating deck.
    hook=rounded(14,9,3,70.7,4.1,AX+23,AY+23)
    throat=box(AX+20.7,AY+21.1,70.4,AX+25.3,AY+30,73.8)
    hook=cut(hook,throat)
    plate=fuse(plate,hook)
    return plate


def clean(shape):
    tool=ShapeUpgrade_UnifySameDomain(shape,True,True,False)
    tool.Build()
    unified=tool.Shape()
    return unified if BRepCheck_Analyzer(unified).IsValid() else shape


def stl(shape,path):
    path.parent.mkdir(parents=True,exist_ok=True)
    BRepMesh_IncrementalMesh(shape,.055,False,.12,True).Perform()
    writer=StlAPI_Writer()
    writer.ASCIIMode=False
    stream=io.BytesIO()
    if not writer.Write(shape,stream):
        raise RuntimeError(path)
    path.write_bytes(stream.getvalue())


def assembly_step(shapes,path):
    app=XCAFApp_Application.GetApplication_s()
    doc=TDocStd_Document(TCollection_ExtendedString("BinXCAF"))
    app.NewDocument(TCollection_ExtendedString("BinXCAF"),doc)
    tool=XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    colors=XCAFDoc_DocumentTool.ColorTool_s(doc.Main())
    root=tool.NewShape()
    TDataStd_Name.Set_s(root,TCollection_ExtendedString("YIJIAN - Folded Collar"))
    for name,shape in zip(PART_NAMES,shapes):
        label=tool.AddShape(shape,False)
        TDataStd_Name.Set_s(label,TCollection_ExtendedString(name))
        colors.SetColor(label,Quantity_Color(.93,.92,.88,Quantity_TOC_RGB),XCAFDoc_ColorGen)
        occurrence=tool.AddComponent(root,label,TopLoc_Location())
        TDataStd_Name.Set_s(occurrence,TCollection_ExtendedString(name))
    tool.UpdateAssemblies()
    writer=STEPCAFControl_Writer()
    writer.SetNameMode(True)
    writer.SetColorMode(True)
    if not writer.Transfer(doc):
        raise RuntimeError("STEP transfer failed")
    with tempfile.TemporaryDirectory() as temp:
        intermediate=Path(temp)/"collar.step"
        if writer.Write(str(intermediate))!=IFSelect_RetDone:
            raise RuntimeError("STEP write failed")
        path.write_bytes(intermediate.read_bytes())


def build(output,work):
    from OCP.BRepTools import BRepTools
    shapes=[]
    stats={}
    for name,make in zip(PART_NAMES,[tray,collar,turntable]):
        print('Building',name,flush=True)
        shape=clean(make())
        count=0
        explorer=TopExp_Explorer(shape,TopAbs_SOLID)
        while explorer.More():
            count+=1
            explorer.Next()
        valid=BRepCheck_Analyzer(shape).IsValid()
        print(name,'solid count',count,'valid',valid,flush=True)
        if count!=1 or not valid:
            raise RuntimeError(f'{name} is not a single valid solid')
        stats[name]={'solid_count':count,'volume_mm3':round(volume(shape),1)}
        shapes.append(shape)
        stl(shape,work/'assembly_meshes'/f'{name}.stl')
        BRepTools.Write_s(shape,str(work/(name+'.brep')))
        oriented=shape
        if name!=PART_NAMES[0]:
            height=TOP if name==PART_NAMES[1] else PLATE_TOP
            oriented=transform(shape,180,(1,0,0),translation=(0,0,height))
        stl(oriented,output/'STL'/f'{name}.stl')
    for i in range(3):
        for j in range(i+1,3):
            stats[f'{i+1}-{j+1}_interference_mm3']=round(volume(intersection(shapes[i],shapes[j])),5)
    (output/'CAD').mkdir(parents=True,exist_ok=True)
    assembly_step(shapes,output/'CAD'/'Yijian_Collar.step')
    (work/'geometry.json').write_text(json.dumps(stats,indent=2),encoding='utf8')
    print(stats,flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=Path('output'))
    parser.add_argument('--work',type=Path,default=Path('build'))
    args=parser.parse_args()
    args.work.mkdir(parents=True,exist_ok=True)
    build(args.output,args.work)
