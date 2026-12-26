// highlight.js with every language it has, and three it doesn't: an own part of the build, loaded at the first code block. Nothing comes from the network.
import hljs from "highlight.js";
import abap from "../vendor/highlight/abap.es.min.js";
import cobol from "../vendor/highlight/cobol.es.min.js";
import solidity from "../vendor/highlight/solidity.es.min.js";

hljs.registerLanguage("abap", abap);
hljs.registerLanguage("cobol", cobol);
hljs.registerLanguage("solidity", solidity);

export default hljs;
