function phase5_export(f,ax,prefix,heading,detail,note)
% Common plotting conventions for private and synthetic reports.
set(ax,"Color","w","XColor","k","YColor","k","Box","off", ...
    "FontName","Arial","FontSize",10,"GridAlpha",.15,"YGrid","on", ...
    "Units","normalized","Position",[.14 .20 .81 .65])
title(ax,heading,"FontSize",12,"FontWeight","normal","Color","k")
subtitle(ax,detail,"FontSize",10,"Color","k")
caption = annotation(f,"textbox",[.02 .005 .96 .09],"String",note, ...
    "HorizontalAlignment","center","EdgeColor","none","Color","k", ...
    "FontName","Arial","FontSize",9,"Interpreter","none");
exportgraphics(f,prefix+".png","Resolution",300,"BackgroundColor","white","Padding",12)
exportgraphics(f,prefix+".pdf","ContentType","vector","BackgroundColor","white","Padding",12)
delete(caption)
end
