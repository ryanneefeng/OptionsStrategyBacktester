function plot_phase5_paths(prefix,label,levels,bands,isGBM,block,note,fit)
% Time is down rows and all paths are represented by columns.
t = (0:size(levels,1)-1).';
n = size(levels,2);
if isGBM
    units = "Price (USD)";
    detail = sprintf("Physical GBM, %d paths, annual μ = %.2f%%, σ = %.2f%%", ...
        n,100*fit.mu,100*fit.sigma);
else
    units = "Equity (USD)";
    detail = sprintf("Moving-block bootstrap, %d paths, %d-session blocks",n,block);
end
% Rasterize only the dense path layer. Preserve vector axes and labels.
bounds = [min(levels,[],"all"),max(levels,[],"all")];
pad = max(diff(bounds)*.03,abs(bounds(1))*1e-5);
bounds = bounds + [-pad,pad];
raster = figure("Visible","off","Color","w","Units","inches","Position",[1 1 7 3.8]);
cleanup = onCleanup(@() close(raster));
a = axes(raster,"Position",[0 0 1 1],"Visible","off","XLim",[0 t(end)], ...
    "YLim",bounds,"NextPlot","add");
% Trace each edge in both directions to close the unfilled patch without
% connecting the terminal value to the initial price by a diagonal.
palette = [41 102 163; 36 133 102; 194 101 37; 135 85 157; 180 73 98; 35 132 148]/255;
opacity = max(.03,min(.4,40/n));
for start = 1:300:n
    for j = 1:size(palette,1)
        indices = (start+j-1):size(palette,1):min(n,start+299);
        if isempty(indices)
            continue
        end
        y = levels(:,indices);
        x = repmat(t,1,size(y,2));
        patch(a,[x;flipud(x)],[y;flipud(y)],palette(j,:),"FaceColor","none", ...
            "EdgeColor",palette(j,:),"EdgeAlpha",opacity,"LineWidth",.2)
    end
end
pixels = print(raster,"-RGBImage","-r300");
clear cleanup
f = figure("Visible","off","Color","w","Position",[100 100 900 580]);
guard = onCleanup(@() close(f));
ax = axes(f);
image(ax,[0 t(end)],fliplr(bounds),pixels)
set(ax,"YDir","normal","XLim",[0 t(end)],"YLim",bounds)
hold(ax,"on")
count = min(n,size(palette,1));
for j = 1:count
    plot(ax,t,levels(:,j),"Color",palette(j,:),"LineWidth",.75)
end
xlabel(ax,"Simulated session")
ylabel(ax,units)
description = string(detail) + sprintf(". First %d paths highlighted by index.",count);
phase5_export(f,ax,prefix+"_all_paths",label+" paths",description,note)
plot_phase5_bands(prefix,label,bands,units,detail,note,isGBM)
end
