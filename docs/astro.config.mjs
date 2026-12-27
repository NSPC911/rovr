// @ts-check
import { defineConfig } from "astro/config";
import starlight from "@astrojs/starlight";
import sitemap from "@astrojs/sitemap";
import { unified } from "@astrojs/markdown-remark";
import { visit } from "unist-util-visit";

// Keep links identical when promoting dev pages to stable.
/** @param {string} url */
function devLink(url) {
  return url.replace(
    /^\/rovr\/(?=$|[?#]|(?:overview|get-started|guides|configuration|features|contributing|reference)(?:[/?#]|$))/,
    "/rovr/dev/",
  );
}

/** @type {import("@astrojs/markdown-remark").RemarkPlugin} */
function versionLinks() {
  return (tree, file) => {
    if (!file.path?.replaceAll("\\", "/").includes("/content/docs/dev/"))
      return;
    visit(tree, (node) => {
      if (node.type === "link" || node.type === "definition") {
        node.url = devLink(node.url);
      } else if ("attributes" in node && Array.isArray(node.attributes)) {
        for (const attr of node.attributes) {
          if (attr.name === "href" && typeof attr.value === "string") {
            attr.value = devLink(attr.value);
          }
        }
      }
    });
  };
}

export default defineConfig({
  site: "https://nspc911.github.io",
  base: "/rovr",
  markdown: { processor: unified({ remarkPlugins: [versionLinks] }) },
  integrations: [
    starlight({
      title: "rovr",
      logo: {
        src: "./src/assets/rovr-icon.svg",
      },
      components: {
        SocialIcons: "./src/components/GithubStats.astro",
      },
      social: [
        {
          icon: "github",
          label: "GitHub",
          href: "https://github.com/NSPC911/rovr",
        },
        {
          icon: "discord",
          label: "Discord",
          href: "https://nspc911.github.io/discord",
        },
      ],
      head: [
        {
          tag: "meta",
          attrs: {
            property: "og:image",
            content:
              "https://github.com/NSPC911/rovr/blob/master/docs/public/rovr_thumb.png?raw=true",
          },
        },
        {
          tag: "meta",
          attrs: {
            property: "twitter:image",
            content:
              "https://github.com/NSPC911/rovr/blob/master/docs/public/rovr_thumb.png?raw=true",
          },
        },
        {
          tag: "script",
          attrs: {
            src: "/rovr/vi-keybinds.js",
            defer: true,
          },
        },
      ],
      customCss: ["./src/fonts/font-face.css", "./src/styles/custom.css"],
      editLink: {
        baseUrl: "https://github.com/NSPC911/rovr/tree/docs/docs",
      },
      tableOfContents: { minHeadingLevel: 1, maxHeadingLevel: 4 },
      lastUpdated: true,
      locales: {
        root: {
          label: "stable",
          lang: "en",
        },
        dev: {
          label: "dev",
          lang: "en",
        },
      },
      sidebar: [
        { label: "overview", slug: "overview" },
        {
          label: "get started",
          items: [
            { label: "installation", slug: "get-started/installation" },
            { label: "tutorial", slug: "get-started/tutorial" },
          ],
        },
        {
          label: "guides",
          items: [
            { label: "user interface", slug: "guides/user-interface" },
            { label: "file operations", slug: "guides/file-operations" },
            { label: "tips and tricks", slug: "guides/tips-and-tricks" },
          ],
        },
        {
          label: "configuration",
          items: [
            { label: "configuration", slug: "configuration/configuration" },
            { label: "theming", slug: "configuration/theming" },
          ],
        },
        {
          label: "features",
          items: [
            { label: "sorting", slug: "features/sorting" },
            {
              label: "detail columns",
              slug: "features/detail-columns",
              badge: { text: "new", variant: "tip" },
            },
            { label: "editors", slug: "features/editor" },
            { label: "previewing files", slug: "features/previewing-files" },
            { label: "image previews", slug: "features/image-previews" },
            { label: "cd on quit", slug: "features/cd-on-quit" },
            { label: "context menu", slug: "features/context-menu" },
            {
              label: "custom openers",
              slug: "features/custom-openers",
              badge: { text: "new", variant: "tip" },
            },
            { label: "shell execution", slug: "features/shell-exec" },
            {
              label: "recycle bin",
              slug: "features/recycle-bin",
              badge: { text: "new", variant: "tip" },
            },
            { label: "integrations", slug: "features/plugins" },
            {
              label: "ipc",
              slug: "features/ipc",
              badge: { text: "new", variant: "tip" },
            },
          ],
        },
        {
          label: "contributing",
          items: [
            {
              label: "how to contribute",
              slug: "contributing/how-to-contribute",
            },
            {
              label: "project structure",
              slug: "contributing/project-structure",
            },
          ],
        },
        {
          label: "reference",
          items: [
            { label: "keybindings", slug: "reference/keybindings" },
            { label: "config schema", slug: "reference/schema" },
          ],
        },
      ],
      plugins: [],
    }),
    sitemap(),
  ],
});
