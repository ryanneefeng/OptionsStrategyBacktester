function plot_phase5_bands(prefix,label,bands,units,detail,note,isGBM)
% Draw the exported pointwise quantiles independently of the dense layer.
t = (0:numel(bands.mean)-1).';
f = figure("Visible","off","Color","w","Position",[100 100 900 580]);
guard = onCleanup(@() close(f));
ax = axes(f);
hold(ax,"on")
fill(ax,[t;flipud(t)],[bands.p05(:);flipud(bands.p95(:))],[.86 .92 .95],"EdgeColor","none")
fill(ax,[t;flipud(t)],[bands.p25(:);flipud(bands.p75(:))],[.59 .77 .84],"EdgeColor","none")
plot(ax,t,bands.mean,"Color",[.09 .34 .54],"LineWidth",1.4)
plot(ax,t,bands.median,"--","Color",[.76 .33 .07],"LineWidth",1.3)
labels = ["5-95%","25-75%","Mean","Median"];
if ~isGBM
    yline(ax,bands.median(1),":","Color",[.33 .33 .33],"LineWidth",1.1)
    labels(end+1) = "Initial equity";
end
axis(ax,"tight")
xlabel(ax,"Simulated session")
ylabel(ax,units)
legend(ax,labels,"Location","best","Box","off", ...
    "TextColor","k","Color","w")
phase5_export(f,ax,prefix+"_bands",label+" pointwise simulation bands",detail,note)
end
