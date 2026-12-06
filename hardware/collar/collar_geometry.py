"""Millimetre B-rep construction helpers. Requires cadquery-ocp-novtk 8.0.1.1."""
import math
from OCP.gp import gp_Pnt, gp_Vec, gp_Dir, gp_Ax2, gp_Ax1, gp_Trsf
from OCP.OCP.collections import HArray1_gp_Pnt
from OCP.GeomAPI import GeomAPI_Interpolate
from OCP.GC import GC_MakeArcOfCircle
from OCP.BRepBuilderAPI import (BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire,
    BRepBuilderAPI_MakeFace, BRepBuilderAPI_Transform)
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse, BRepAlgoAPI_Common
from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCP.BRep import BRep_Builder
from OCP.TopoDS import TopoDS_Compound
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps


def line(a,b):
    return BRepBuilderAPI_MakeEdge(gp_Pnt(*a),gp_Pnt(*b)).Edge()


def arc(a,b,c):
    return BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(gp_Pnt(*a),gp_Pnt(*b),gp_Pnt(*c)).Value()).Edge()


def spline(points):
    arr=HArray1_gp_Pnt(1,len(points))
    for j,pt in enumerate(points,1):
        arr.SetValue(j,gp_Pnt(*pt))
    interp=GeomAPI_Interpolate(arr,False,1e-7)
    interp.Perform()
    return BRepBuilderAPI_MakeEdge(interp.Curve()).Edge()


def wire(edges):
    builder=BRepBuilderAPI_MakeWire()
    for edge in edges:
        builder.Add(edge)
    return builder.Wire()


def polygon(points):
    return wire([line(p,points[(i+1)%len(points)]) for i,p in enumerate(points)])


def extrude(outline,direction):
    return BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(outline).Face(),gp_Vec(*direction)).Shape()


def box(x0,y0,z0,x1,y1,z1):
    return BRepPrimAPI_MakeBox(gp_Pnt(x0,y0,z0),gp_Pnt(x1,y1,z1)).Shape()


def cyl(x,y,z,r,h):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x,y,z),gp_Dir(0,0,1)),r,h).Shape()


def transform(shape, angle=0, axis=(0,0,1), center=(0,0,0), translation=(0,0,0)):
    if angle:
        tr=gp_Trsf()
        tr.SetRotation(gp_Ax1(gp_Pnt(*center),gp_Dir(*axis)),math.radians(angle))
        shape=BRepBuilderAPI_Transform(shape,tr,True).Shape()
    if any(translation):
        tr=gp_Trsf()
        tr.SetTranslation(gp_Vec(*translation))
        shape=BRepBuilderAPI_Transform(shape,tr,True).Shape()
    return shape


def compound(shapes):
    builder=BRep_Builder()
    result=TopoDS_Compound()
    builder.MakeCompound(result)
    for shape in shapes:
        builder.Add(result,shape)
    return result


def boolean(op,a,b):
    tool=op(a,b)
    if not tool.IsDone():
        raise RuntimeError(op.__name__)
    return tool.Shape()


def cut(a,*tools):
    for b in tools:
        a=boolean(BRepAlgoAPI_Cut,a,b)
    return a


def fuse(a,*shapes):
    for b in shapes:
        a=boolean(BRepAlgoAPI_Fuse,a,b)
    return a


def intersection(a,b):
    return boolean(BRepAlgoAPI_Common,a,b)


def volume(shape):
    props=GProp_GProps()
    BRepGProp.VolumeProperties_s(shape,props)
    return abs(props.Mass())


def profile(w,d,r,z,drop=0,x=0,y=0):
    """Eight ordered edges. The front edge follows the lower point of a folded collar."""
    a,b=w/2,d/2
    k=r/math.sqrt(2)
    def pt(X,Y,Z=z):
        return (X+x,Y+y,Z)
    if drop:
        points=[]
        for t,f in [(-1,0),(-.85,.08),(-.6,.32),(-.28,.73),(0,1),(.28,.73),(.6,.32),(.85,.08),(1,0)]:
            points.append(pt(t*(a-r),-b,z-drop*f))
        front=spline(points)
    else:
        front=line(pt(-a+r,-b),pt(a-r,-b))
    return wire([front,arc(pt(a-r,-b),pt(a-r+k,-b+r-k),pt(a,-b+r)),
        line(pt(a,-b+r),pt(a,b-r)),
        arc(pt(a,b-r),pt(a-r+k,b-r+k),pt(a-r,b)),
        line(pt(a-r,b),pt(-a+r,b)),
        arc(pt(-a+r,b),pt(-a+r-k,b-r+k),pt(-a,b-r)),
        line(pt(-a,b-r),pt(-a,-b+r)),
        arc(pt(-a,-b+r),pt(-a+r-k,-b+r-k),pt(-a+r,-b))])


def rounded(w,d,r,z,h,x=0,y=0):
    return extrude(profile(w,d,r,z,x=x,y=y),(0,0,h))


def loft(wires):
    builder=BRepOffsetAPI_ThruSections(True,True,1e-6)
    builder.CheckCompatibility(False)
    for section in wires:
        builder.AddWire(section)
    builder.Build()
    if not builder.IsDone():
        raise RuntimeError("Loft failed")
    return builder.Shape()


def hexagon(x,y,z,flat,h):
    radius=flat/math.sqrt(3)
    pts=[(x+radius*math.cos(i*math.pi/3),y+radius*math.sin(i*math.pi/3),z) for i in range(6)]
    return extrude(polygon(pts),(0,0,h))


def annular_slot(x,y,z,r,half_width,start,end,h):
    def p(rad,angle):
        a=math.radians(angle)
        return (x+rad*math.cos(a),y+rad*math.sin(a),z)
    middle=(start+end)/2
    outside,inside=r+half_width,r-half_width
    outline=wire([arc(p(outside,start),p(outside,middle),p(outside,end)),
        line(p(outside,end),p(inside,end)),arc(p(inside,end),p(inside,middle),p(inside,start)),
        line(p(inside,start),p(outside,start))])
    body=extrude(outline,(0,0,h))
    for angle in [start,end]:
        X,Y,_=p(r,angle)
        body=fuse(body,cyl(X,Y,z,half_width,h))
    return body
