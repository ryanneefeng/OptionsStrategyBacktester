function plot_phase5(report, selection)
%PLOT_PHASE5 Reproduce simulations from a completed Python analytics report.
% plot_phase5(report) plots GBM and every available portfolio.
% plot_phase5(report, ["gbm","long_call"]) limits the plotted series.
% Use an external report. Each call writes to a fresh subdirectory.
arguments
    report (1,1) string
    selection string = strings(0)
end
assert(isfile(fullfile(report,"complete.json")), "Incomplete analytics report")
source = fullfile(report,"development","simulation");
info = jsondecode(fileread(fullfile(source,"summary.json")));
assert(strcmp(info.calibration,"development"), "Unexpected simulation stage")
cfg = info.config;
keys = ["gbm"; string(fieldnames(info.portfolios))];
if ~isempty(selection)
    assert(all(ismember(selection,keys),"all"), "Unknown simulation")
    keys = intersect(keys,selection(:),"stable");
end
destination = fullfile(report,"matlab_figures");
assert(~isfolder(destination), "Use a report without a matlab_figures directory")
mkdir(destination)
origin = "Private research";
if cfg.synthetic
    origin = "Synthetic illustration";
end
stamp = origin + "   |   Development   |   " + info.first + " to " + info.last;
for k = 1:numel(keys)
    key = keys(k);
    label = replace(key,"_"," ");
    label = upper(extractBefore(label,2)) + extractAfter(label,1);
    label = replace(label,"Cash secured","Cash-secured");
    note = stamp;
    if key == "gbm"
        label = "Underlying price";
        available = ~isfield(info.gbm,"unavailable");
    else
        model = info.portfolios.(key);
        available = isfield(model,"baseline") && ~isfield(model.baseline,"unavailable");
        note = [stamp + "   |   " + replace(cfg.policy,"_"," "), ...
            "No early assignment. PM cash proxy and simplified collateral. Covered call and collar omit dividends."];
    end
    if ~available
        fprintf("Skipping %s. See simulation/summary.json for reason.\n",key)
        continue
    end
    levels = readLevels(fullfile(source,key+"_levels.f64"),cfg.horizon+1,cfg.paths);
    bands = jsondecode(fileread(fullfile(source,key+"_trajectory.json")));
    % Reject misaligned files before drawing any lines for this model.
    tol = 1e-10 * max(1,max(abs(levels),[],"all"));
    assert(all(abs(mean(levels,2)-bands.mean(:)) < tol), "Mean trajectory mismatch")
    % NumPy linear quantiles use fractional zero-based ranks (N-1)*p.
    ordered = sort(levels,2);
    names = ["p05","p25","median","p75","p95"];
    expected = linearQuantile(ordered,[.05 .25 .5 .75 .95]);
    for j = 1:numel(names)
        actual = bands.(names(j));
        assert(all(abs(expected(:,j)-actual(:)) < tol), "Equity quantile mismatch")
    end
    prefix = fullfile(destination,key);
    plot_phase5_paths(prefix,label,levels,bands,key=="gbm",cfg.length,note,info.gbm)
    if key ~= "gbm"
        data = readtable(fullfile(source,key+"_paths.csv"));
        losses = 1 - min(levels ./ cummax(levels,1),[],1);
        assert(height(data)==cfg.paths && all(abs(data.max_drawdown-losses.') < 1e-12), ...
            "Drawdown mismatch")
        pnl = (levels(end,:)-levels(1,:)).';
        pnl(abs(pnl) <= 1e-14*levels(1,1)) = 0;
        assert(all(abs(data.terminal_pnl-pnl) < tol) && all(sign(data.terminal_pnl)==sign(pnl)), ...
            "Terminal PnL mismatch")
        verifySummary(pnl,losses,model.baseline,cfg.confidence,tol)
        plot_phase5_distributions(prefix,label,data,cfg.horizon,note)
    end
    fprintf("Rendered %s (%d paths)\n",key,cfg.paths)
end
end

function q = linearQuantile(x,p)
rank = 1 + (size(x,2)-1)*p;
w = rank-floor(rank);
q = x(:,floor(rank)).*(1-w) + x(:,ceil(rank)).*w;
end

function verifySummary(pnl,dd,s,c,tol)
n = numel(pnl);
counts = [sum(pnl>0),sum(pnl<0),sum(pnl==0)];
assert(isequal(counts,[s.counts.positive,s.counts.negative,s.counts.zero]), "Count mismatch")
prob = s.probabilities;
assert(all(abs(counts/n-[prob.positive,prob.negative,prob.zero]) < 1e-12), "Probability mismatch")
assert(abs(mean(pnl)-s.mean_pnl)<tol && abs(median(pnl)-s.median_pnl)<tol, "PnL summary mismatch")
assert(abs(mean(dd)-s.mean_max_drawdown)<1e-12 && ...
    abs(linearQuantile(sort(dd),.95)-s.p95_max_drawdown)<1e-12, "Drawdown summary mismatch")
loss = sort(-pnl,"descend");
mass = (1-c)*n;
if round(mass)>0 && abs(mass-round(mass))<1e-10
    mass = round(mass);
end
weights = min(1,max(0,mass-(0:n-1).'));
assert(abs(loss(min(n,floor(mass)+1))-s.var)<tol && ...
    abs(sum(loss.*weights)/mass-s.expected_shortfall)<tol, "Terminal risk mismatch")
end

function values = readLevels(file, rows, cols)
fid = fopen(file,"r","ieee-le");
assert(fid ~= -1, "Missing path matrix")
cleanup = onCleanup(@() fclose(fid));
[values,count] = fread(fid,[rows,cols],"*double");
assert(count == rows*cols && isempty(fread(fid,1,"uint8")), "Matrix size mismatch")
assert(all(isfinite(values),"all") && all(values>0,"all"), "Invalid path")
end
