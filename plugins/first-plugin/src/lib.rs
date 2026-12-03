use ito_rs::models::manga::{Chapter, ContentRating, Manga, PageResult, Status, Viewer};
use ito_rs::models::{
    CatalogCompleteness, CatalogScope, ChapterCatalog, ContentKind, FilterItem, HomeComponent,
    HomeComponentValue, HomeLayout, Listing, Page, PageContent,
};
use ito_rs::provider::MangaProvider;
use ito_rs::{Error, Result, export_manga_plugin};

const PLUGIN_ID: &str = "com.atiinlabs.first_plugin";
const MANGA_KEY: &str = "night-signal";
const CHAPTER_KEY: &str = "night-signal-1";
const TITLE: &str = "Night Signal";
const PAGE_KEY: &str = "night-signal.png";

struct FirstPlugin;

impl MangaProvider for FirstPlugin {
    fn get_home() -> Result<HomeLayout> {
        Ok(HomeLayout {
            components: vec![HomeComponent {
                title: Some("Sample library".into()),
                subtitle: None,
                value: HomeComponentValue::Scroller(
                    vec![sample_manga()],
                    Some(Listing {
                        id: "sample-library".into(),
                        name: "Sample library".into(),
                        kind: 0,
                    }),
                ),
            }],
        })
    }

    fn get_manga_list(_: Listing, page: i32) -> Result<PageResult> {
        Self::get_search_manga_list("", page, Vec::new())
    }

    fn get_search_manga_list(query: &str, page: i32, _: Vec<FilterItem>) -> Result<PageResult> {
        let entries = if page == 1
            && TITLE
                .to_ascii_lowercase()
                .contains(&query.trim().to_ascii_lowercase())
        {
            vec![sample_manga()]
        } else {
            Vec::new()
        };
        Ok(PageResult {
            entries,
            has_next_page: false,
        })
    }

    fn get_manga_update(manga: Manga, needs_details: bool, needs_chapters: bool) -> Result<Manga> {
        if manga.key != MANGA_KEY {
            return Err(Error::NotFound("Unknown title".into()));
        }
        let mut manga = if needs_details { sample_manga() } else { manga };
        if needs_chapters {
            manga.chapters = Some(vec![Chapter {
                title: Some("A light on the ridge".into()),
                chapter: Some(1.0),
                lang: Some("en".into()),
                ..Chapter::new(CHAPTER_KEY, ContentKind::Images)
            }]);
            manga.catalog = Some(ChapterCatalog {
                scope: CatalogScope::Visible,
                completeness: CatalogCompleteness::Complete,
            });
        }
        Ok(manga)
    }

    fn get_page_list(manga: Manga, chapter: Chapter) -> Result<Vec<Page>> {
        if manga.key != MANGA_KEY || chapter.key != CHAPTER_KEY {
            return Err(Error::NotFound("Unknown chapter".into()));
        }
        Ok(vec![Page {
            index: 0,
            content: PageContent::Url(bundled_image()),
            has_description: false,
            description: None,
            headers: None,
        }])
    }

    // The sample supplies an embedded image so it works without an image server.
    fn handle_image(key: &str) -> Result<Vec<u8>> {
        if key != PAGE_KEY {
            return Err(Error::NotFound("Unknown image".into()));
        }
        Ok(include_bytes!("../page.png").to_vec())
    }
}

fn bundled_image() -> String {
    format!("ito://{PLUGIN_ID}/{PAGE_KEY}")
}

fn sample_manga() -> Manga {
    Manga {
        key: MANGA_KEY.into(),
        title: TITLE.into(),
        authors: Some(vec!["Ito Docs".into()]),
        artist: None,
        description: Some("At dusk, a radio picks up a signal from an empty ridge.".into()),
        tags: None,
        cover: Some(bundled_image()),
        url: None,
        status: Status::Completed,
        content_rating: ContentRating::Safe,
        nsfw: 0,
        viewer: Viewer::Ltr,
        chapters: None,
        catalog: None,
    }
}

export_manga_plugin!(FirstPlugin);

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn search_result_opens_its_chapter_and_embedded_image() -> Result<()> {
        let result = FirstPlugin::get_search_manga_list(" SIGNAL ", 1, Vec::new())?;
        let [entry] = result.entries.as_slice() else {
            panic!("Expected one result for SIGNAL");
        };
        let details = FirstPlugin::get_manga_update(entry.clone(), true, true)?;
        let Some([chapter]) = details.chapters.as_deref() else {
            panic!("Expected one chapter for {}", details.title);
        };
        let pages = FirstPlugin::get_page_list(details.clone(), chapter.clone())?;
        let [
            Page {
                content: PageContent::Url(url),
                ..
            },
        ] = pages.as_slice()
        else {
            panic!("Expected a single image page in {}", chapter.key);
        };
        let manifest: serde_json::Value =
            serde_json::from_str(include_str!("../manifest.json")).expect("valid sample manifest");
        let plugin_id = manifest["id"].as_str().expect("manifest has a plugin ID");
        let prefix = format!("ito://{plugin_id}/");
        assert!(
            details
                .cover
                .as_deref()
                .is_some_and(|url| url.starts_with(&prefix)),
            "cover must route to the manifest's plugin ID"
        );
        let key = url
            .strip_prefix(&prefix)
            .expect("chapter page must route to the manifest's plugin ID");
        assert!(FirstPlugin::handle_image(key)?.starts_with(b"\x89PNG\r\n\x1a\n"));
        Ok(())
    }

    #[test]
    fn search_does_not_repeat_page_one_or_match_an_unrelated_title() -> Result<()> {
        assert!(!FirstPlugin::get_search_manga_list("night", 1, Vec::new())?.has_next_page);
        assert!(
            FirstPlugin::get_search_manga_list("night", 2, Vec::new())?
                .entries
                .is_empty()
        );
        assert!(
            FirstPlugin::get_search_manga_list("daylight", 1, Vec::new())?
                .entries
                .is_empty()
        );
        Ok(())
    }
}
