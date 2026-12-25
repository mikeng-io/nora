// Asks for the opened page's own code while the app is still on its way, or it would be asked for only once the app has run. The build says what PAGES is.
for (const href of PAGES[location.pathname] ?? []) document.head.append(Object.assign(document.createElement("link"), { rel: "modulepreload", href, referrerPolicy: "no-referrer" }));
