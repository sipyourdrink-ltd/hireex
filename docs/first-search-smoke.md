# First search with fictional data

Use a **fresh [Hireex Lite workspace](../README.md#start-with-docker)** for
this check. It saves a profile and a job. Leave Auto and live sources off.
You need no CV, account, API key or model.

1. In setup, choose **Enter details by hand instead**. Set **Target roles**
   to `Platform Engineer` and **Skills** to `Python`. Select **Looks right,
   continue**, leave sources unchecked, choose **No model** and select **Finish**.
2. In **Settings → Sources**, find **Paste Airtable CSV** and paste this
   single line, without a header.

   ```csv
   5/12/2026,Engineering,Sample Platform Engineer,Example Robotics,Tools,https://robotics.example/jobs/platform/
   ```

3. Select **Import from Airtable**. Hireex reads the pasted row locally.
   Expect **Collected: 1**. The example URL is fictional, so leave it unopened.
4. In **Jobs**, type `Platform` in the search box and press Enter. Expect
   one result, **Sample Platform Engineer** at **Example Robotics**.
5. Open the job, select **Save**, close the job and open **Saved**.
   After you reload the page, the same job should still appear once.

This checks search and saving on collected jobs. To collect new listings from
a live source, follow [Your first useful result](getting-started.md).
