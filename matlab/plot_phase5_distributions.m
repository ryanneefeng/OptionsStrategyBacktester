function plot_phase5_distributions(prefix,label,data,horizon,note)
% Use the exported USD outcomes and positive maximum drawdown fractions.
pnl = data.terminal_pnl;
detail = sprintf("%d paths over %d sessions, positive %.2f%%, negative %.2f%%, zero %.2f%%", ...
    height(data),horizon,100*mean(pnl>0),100*mean(pnl<0),100*mean(pnl==0));
f = figure("Visible","off","Color","w","Position",[100 100 900 580]);
guard = onCleanup(@() close(f));
ax = axes(f);
distribution(ax,pnl,[.09 .34 .54])
xline(ax,0,"k--")
xlabel(ax,"Terminal PnL (USD)")
phase5_export(f,ax,prefix+"_terminal",label+" terminal PnL",detail,note)
cla(ax,"reset")
distribution(ax,100*data.max_drawdown,[0 .5 .4])
xlabel(ax,"Maximum drawdown (%)")
detail = sprintf("%d paths over %d sessions",height(data),horizon);
phase5_export(f,ax,prefix+"_drawdown",label+" maximum drawdown",detail,note)
end

function distribution(ax,values,color)
if min(values)==max(values)
    edges = values(1)+[-.5 .5];
else
    edges = linspace(min(values),max(values),51);
end
histogram(ax,values,edges,"FaceColor",color,"FaceAlpha",1,"EdgeColor","w")
ylabel(ax,"Paths")
end
