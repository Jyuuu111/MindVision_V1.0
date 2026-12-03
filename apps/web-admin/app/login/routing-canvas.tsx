"use client";

import { useEffect, useRef } from "react";

type Point = [number, number];
const links: Point[][] = [
  [[62, 158], [128, 192], [185, 162], [273, 207]],
  [[126, 274], [187, 242], [218, 258], [292, 220]],
  [[594, 142], [537, 171], [509, 157], [419, 203]],
  [[562, 273], [516, 250], [491, 263], [412, 224]],
];
const outline: Point[] = [[0,-57],[98,-7],[105,0],[98,7],[7,54],[0,57],[-7,54],[-98,7],[-105,0],[-98,-7]];

function path(g: CanvasRenderingContext2D, points: Point[], closed = false) {
  g.beginPath();
  points.forEach(([x,y], i) => i ? g.lineTo(x,y) : g.moveTo(x,y));
  if (closed) g.closePath();
}

function tile(g: CanvasRenderingContext2D, x:number, y:number, scale:number, top:string, edge:string) {
  g.save(); g.translate(x,y); g.scale(scale,scale);
  path(g, outline.map(([u,v]) => [u,v+9]), true);
  g.fillStyle = "#0b2530"; g.fill(); g.strokeStyle = "#29716e"; g.lineWidth = 1; g.stroke();
  path(g, outline, true);
  const face = g.createLinearGradient(0,-57,0,57); face.addColorStop(0,top); face.addColorStop(1,"#143e46");
  g.fillStyle=face; g.fill(); g.strokeStyle=edge; g.stroke();
  g.restore();
}

function drawCircuit(g: CanvasRenderingContext2D) {
  g.save();
  g.lineWidth = 0.8;
  for (let i=-18;i<42;i++) {
    const y=i*19;
    path(g, [[-35,y],[705,y+370]]); g.strokeStyle="rgba(101,175,172,0.115)"; g.stroke();
    path(g, [[-35,y],[705,y-370]]); g.stroke();
  }
  const glow=g.createRadialGradient(345,195,10,345,195,170);
  glow.addColorStop(0,"rgba(38,200,169,.23)"); glow.addColorStop(1,"rgba(25,147,153,0)");
  g.fillStyle=glow; g.fillRect(160,10,380,350);
  links.forEach((points,i) => {
    path(g,points);
    g.strokeStyle="#183f45"; g.lineWidth=5; g.stroke();
    g.strokeStyle=i%2 ? "#63a093" : "#4fc6b3"; g.lineWidth=1.25; g.stroke();
    const [x,y]=points[0];
    tile(g,x,y,.16,"#205d5d","#68b7a9");
    g.beginPath(); g.ellipse(x,y,3.4,1.9,0,0,2*Math.PI);
    g.fillStyle="#a9efd9"; g.fill();
  });
  [0,1,2].forEach(i => {
    const offset=i*19;
    tile(g,345,222-offset,1.15-i*.025,["#19474c","#1f5b5e","#36746e"][i],["#408b82","#55aea1","#9de3d3"][i]);
  });
  // Project a nested circuit pattern onto the upper plane of the stack.
  g.save(); g.translate(345,184); g.transform(.89,.45,-.89,.45,0,0);
  for (let i=0;i<9;i++) {
    const v=-47+i*12;
    path(g,[[-53,v],[-43,v],[-36,v*.72]]); g.strokeStyle="#6ca89d"; g.lineWidth=1;g.stroke();
    path(g,[[45,v],[53,v]]);g.stroke();path(g,[[v,46],[v,55]]);g.stroke();
  }
  g.fillStyle="#164440"; g.fillRect(-36,-36,72,72); g.strokeStyle="#a4e1cd";g.lineWidth=1.3;g.strokeRect(-36,-36,72,72);
  path(g,[[-22,16],[-22,-14],[-6,7],[9,-14],[9,16]]);g.strokeStyle="#c5f5df";g.lineWidth=3.7;g.lineJoin="round";g.stroke();
  path(g,[[5,-14],[17,13],[27,-14]]);g.stroke();g.restore();
  g.restore();
}

export function RoutingCanvas() {
  const canvas=useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const el=canvas.current;
    if (!el) return;
    const ctx=el.getContext("2d");
    const backing=document.createElement("canvas");
    const bg=backing.getContext("2d");
    if (!ctx || !bg) return;
    const motion=window.matchMedia("(prefers-reduced-motion: reduce)");
    let width=0, height=0, scale=1, tx=0, ty=0, pixel=1, frame=0;
    function paint(time:number) {
      if (!ctx || !el) return;
      ctx.setTransform(1,0,0,1,0,0);
      ctx.clearRect(0,0,el.width,el.height);
      ctx.drawImage(backing,0,0);
      ctx.setTransform(pixel*scale,0,0,pixel*scale,tx*pixel,ty*pixel);
      links.forEach((pts,i) => {
        const phase=(time/4000+i*.27)%1;
        const n=phase*(pts.length-1), j=Math.floor(n);
        const [x,y]=pts[j], [nx,ny]=pts[j+1];
        ctx.beginPath();
        ctx.arc(x+(nx-x)*(n-j), y+(ny-y)*(n-j),2,0,Math.PI*2);
        ctx.fillStyle="#b6f8dc";ctx.fill();
      });
      if (!motion.matches && !document.hidden) frame=requestAnimationFrame(paint);
    }
    function fit() {
      if (!el || !bg) return;
      cancelAnimationFrame(frame);
      const bounds=el.getBoundingClientRect();
      width=bounds.width; height=bounds.height;
      if (!width || !height) return;
      pixel=Math.min(window.devicePixelRatio||1,2);
      el.width=backing.width=Math.round(width*pixel);
      el.height=backing.height=Math.round(height*pixel);
      scale=Math.min(width/660,height/318);
      tx=(width-660*scale)/2; ty=(height-318*scale)/2-12*scale;
      bg.setTransform(pixel*scale,0,0,pixel*scale,tx*pixel,ty*pixel);
      drawCircuit(bg);
      paint(0);
    }
    const observer=new ResizeObserver(fit);
    observer.observe(el); motion.addEventListener("change",fit); document.addEventListener("visibilitychange",fit);
    fit();
    return () => {observer.disconnect();motion.removeEventListener("change",fit);document.removeEventListener("visibilitychange",fit);cancelAnimationFrame(frame);};
  },[]);
  return <canvas className="mv-auth-circuit" ref={canvas} aria-hidden="true"/>;
}
